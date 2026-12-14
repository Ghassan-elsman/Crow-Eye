"""Round CS: the OneDrive account keys every
test_cs_* file reads, as real hives and as the values a reader hands back.

WHAT IS REAL HERE. The key and value names are OneDrive's own, under each
user's NTUSER.DAT:

    Software\\Microsoft\\OneDrive\\Accounts\\Personal
        UserEmail, cid, UserFolder, LastSignInTime (and more housekeeping)
    Software\\Microsoft\\OneDrive\\Accounts\\Business1   (Business2... per tenant)
        UserEmail, UserName, DisplayName (the tenant's name), ConfiguredTenantId,
        cid, UserFolder ("C:\\Users\\<you>\\OneDrive - <tenant>"),
        Business (REG_DWORD 1), ServiceEndpointUri, SPOResourceId,
        ClientFirstSignInTimestamp, LastSignInTime

The people, addresses, ids and the tenant are invented (Contoso is Microsoft's
own example tenant). No token, password or cookie is here: OneDrive keeps
none in these keys, and the one value named like a secret
(PLANTED_SECRET_NAME) holds a placeholder, so a test can prove that a value
the allow-list does not name is never read.

THE HIVES ARE WRITTEN BY WINDOWS (the method of
correlation_engine/tests/test_user_account_times.py): RegLoadAppKey creates a
private hive file, the values go in through RegSetValueEx. python-registry
then reads records Windows wrote, never hand-built regf bytes. Windows only.
"""
import ctypes
import os
import struct

BS = chr(92)
REG_SZ, REG_EXPAND_SZ, REG_BINARY, REG_DWORD, REG_QWORD = 1, 2, 3, 4, 11
KEY_ALL_ACCESS = 0xF003F

ACCOUNTS = BS.join(["Software", "Microsoft", "OneDrive", "Accounts"])

OPS_USER = "opsdesk"
RECEPTION_USER = "reception"

WORK_EMAIL = "ops@contoso.com"
WORK_USERNAME = "Ops Desk"
WORK_TENANT = "Contoso"
WORK_TENANT_ID = "72f988bf-86f1-41af-91ab-2d7cd011db47"
WORK_CID = "8f3e0c2a1d4b4c5e"
WORK_FOLDER = "C:" + BS + "Users" + BS + OPS_USER + BS + "OneDrive - Contoso"
SECOND_EMAIL = "ops@fabrikam.com"
SECOND_TENANT = "Fabrikam"
HOME_EMAIL = "analyst@example.com"
HOME_CID = "a1b2c3d4e5f60718"
HOME_FOLDER = "C:" + BS + "Users" + BS + OPS_USER + BS + "OneDrive"

PLANTED_SECRET_NAME = "AccessToken"
PLANTED_SECRET_VALUE = "PLANTED-NOT-A-REAL-TOKEN-CS"
# OneDrive's own housekeeping values: real, and not an account's identity,
# so never read (a URL that carries the user's personal site, a resource id,
# times the server already has from the run)
NOT_READ = ("ServiceEndpointUri", "SPOResourceId", "ClientFirstSignInTimestamp",
            "LastSignInTime", PLANTED_SECRET_NAME)

# The allow-list the contract fixes (CS-TEST-CONTRACT.md).
ALLOWED = ("UserEmail", "UserName", "DisplayName", "ConfiguredTenantId", "cid",
           "UserFolder", "Business")


def sz(text):
    return (REG_SZ, (text + "\0").encode("utf-16-le"))


def dw(n):
    return (REG_DWORD, struct.pack("<I", n))


def qw(n):
    return (REG_QWORD, struct.pack("<Q", n))


def personal_values():
    return {
        "UserEmail": sz(HOME_EMAIL),
        "cid": sz(HOME_CID),
        "UserFolder": sz(HOME_FOLDER),
        "LastSignInTime": dw(1762800000),
    }


def business1_values():
    return {
        "UserEmail": sz(WORK_EMAIL),
        "UserName": sz(WORK_USERNAME),
        "DisplayName": sz(WORK_TENANT),
        "ConfiguredTenantId": sz(WORK_TENANT_ID),
        "cid": sz(WORK_CID),
        "UserFolder": sz(WORK_FOLDER),
        "Business": dw(1),
        "ServiceEndpointUri": sz("https://contoso-my.sharepoint.com/personal/"
                                 "ops_contoso_com/_api"),
        "SPOResourceId": sz("https://contoso-my.sharepoint.com/"),
        "ClientFirstSignInTimestamp": qw(133999000000000000),
        "LastSignInTime": dw(1762800000),
        PLANTED_SECRET_NAME: sz(PLANTED_SECRET_VALUE),
    }


def business2_values():
    return {
        "UserEmail": sz(SECOND_EMAIL),
        "DisplayName": sz(SECOND_TENANT),
        "Business": dw(1),
    }


# The rows the collector gives for opsdesk's hive (Personal and Business1),
# as (name, value, key_path): the value as text, a DWORD as its number.
def expected_rows(with_business2=False):
    rows = [
        ("Personal" + BS + "UserEmail", HOME_EMAIL, "Personal"),
        ("Personal" + BS + "cid", HOME_CID, "Personal"),
        ("Personal" + BS + "UserFolder", HOME_FOLDER, "Personal"),
        ("Business1" + BS + "UserEmail", WORK_EMAIL, "Business1"),
        ("Business1" + BS + "UserName", WORK_USERNAME, "Business1"),
        ("Business1" + BS + "DisplayName", WORK_TENANT, "Business1"),
        ("Business1" + BS + "ConfiguredTenantId", WORK_TENANT_ID, "Business1"),
        ("Business1" + BS + "cid", WORK_CID, "Business1"),
        ("Business1" + BS + "UserFolder", WORK_FOLDER, "Business1"),
        ("Business1" + BS + "Business", "1", "Business1"),
    ]
    if with_business2:
        rows += [
            ("Business2" + BS + "UserEmail", SECOND_EMAIL, "Business2"),
            ("Business2" + BS + "DisplayName", SECOND_TENANT, "Business2"),
            ("Business2" + BS + "Business", "1", "Business2"),
        ]
    return sorted((n, v, ACCOUNTS + BS + k) for n, v, k in rows)


# -- the values as a reader hands them back ----------------------------------

def _decoded(item):
    vtype, data = item
    if vtype in (REG_SZ, REG_EXPAND_SZ):
        return data.decode("utf-16-le").rstrip("\0")
    if vtype == REG_DWORD:
        return struct.unpack("<I", data)[0]
    if vtype == REG_QWORD:
        return struct.unpack("<Q", data)[0]
    return data


class Readers(object):
    """values(path) and subkeys(path) over a dict tree, in the two shapes the
    parsers' readers give: bare values (`pairs` False) or (data, type) pairs,
    and value names in any case (`lower`: offline value-name matching is
    case-sensitive and winreg's is not)."""

    def __init__(self, tree, pairs=False, lower=False, raise_on=None):
        self.tree = tree            # {key path: {value name: (type, bytes)}}
        self.pairs = pairs
        self.lower = lower
        self.raise_on = raise_on
        self.asked = []

    def values(self, path):
        self.asked.append(("values", path))
        if self.raise_on and self.raise_on in path:
            raise OSError("reader failed on " + path)
        found = self.tree.get(path)
        if found is None:
            return {}
        out = {}
        for name, item in found.items():
            v = _decoded(item)
            out[name.lower() if self.lower else name] = (
                (v, item[0]) if self.pairs else v)
        return out

    def subkeys(self, path):
        self.asked.append(("subkeys", path))
        if self.raise_on and self.raise_on in path:
            raise OSError("reader failed on " + path)
        prefix = path + BS
        out = []
        for key in self.tree:
            if key.startswith(prefix):
                rest = key[len(prefix):].split(BS)[0]
                if rest not in out:
                    out.append(rest)
        return out


def ops_tree(with_business2=False, extra=None):
    tree = {ACCOUNTS + BS + "Personal": personal_values(),
            ACCOUNTS + BS + "Business1": business1_values()}
    if with_business2:
        tree[ACCOUNTS + BS + "Business2"] = business2_values()
    tree.update(extra or {})
    return tree


# -- real hives, written by Windows ------------------------------------------

def build_hive(path, spec):
    """spec: [(key path, {value name: (type, bytes)})]."""
    from ctypes import wintypes
    adv = ctypes.WinDLL("advapi32")
    HKEY = wintypes.HANDLE
    adv.RegLoadAppKeyW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(HKEY),
                                   wintypes.DWORD, wintypes.DWORD,
                                   wintypes.DWORD]
    adv.RegCreateKeyExW.argtypes = [HKEY, wintypes.LPCWSTR, wintypes.DWORD,
                                    wintypes.LPWSTR, wintypes.DWORD,
                                    wintypes.DWORD, ctypes.c_void_p,
                                    ctypes.POINTER(HKEY),
                                    ctypes.POINTER(wintypes.DWORD)]
    adv.RegSetValueExW.argtypes = [HKEY, wintypes.LPCWSTR, wintypes.DWORD,
                                   wintypes.DWORD, ctypes.c_char_p,
                                   wintypes.DWORD]
    adv.RegCloseKey.argtypes = [HKEY]
    adv.RegFlushKey.argtypes = [HKEY]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    root = HKEY()
    rc = adv.RegLoadAppKeyW(path, ctypes.byref(root), KEY_ALL_ACCESS, 0, 0)
    if rc != 0:
        raise OSError("RegLoadAppKey(%s) failed: %d" % (path, rc))
    try:
        for key_path, values in spec:
            hk = HKEY()
            rc = adv.RegCreateKeyExW(root, key_path, 0, None, 0,
                                     KEY_ALL_ACCESS, None, ctypes.byref(hk),
                                     None)
            if rc != 0:
                raise OSError("RegCreateKeyEx(%s) failed: %d" % (key_path, rc))
            try:
                for name, (vtype, data) in values.items():
                    rc = adv.RegSetValueExW(hk, name, 0, vtype, data,
                                            len(data))
                    if rc != 0:
                        raise OSError("RegSetValueEx(%s\\%s) failed: %d"
                                      % (key_path, name, rc))
            finally:
                adv.RegCloseKey(hk)
        adv.RegFlushKey(root)
    finally:
        adv.RegCloseKey(root)


PUTTY = BS.join(["Software", "SimonTatham", "PuTTY", "Sessions", "backup-server"])


def write_case(hive_dir, with_business2=False):
    """A case's Registry_Hives: SYSTEM and SOFTWARE (the parser refuses a
    case without SYSTEM), opsdesk's NTUSER.DAT with Personal and Business1
    (and Business2), and reception's with no OneDrive account at all.
    Each user's hive sits in its own Users\\<name>\\ folder, as the
    collectors place them (user_artifact_paths). A PuTTY session on each is
    the control: an ApplicationArtifacts row the parser already writes."""
    build_hive(os.path.join(hive_dir, "SYSTEM"), [
        ("Select", {"Current": dw(1)}),
        (BS.join(["ControlSet001", "Control", "ComputerName", "ComputerName"]),
         {"ComputerName": sz("WORKSTATION-02")}),
    ])
    build_hive(os.path.join(hive_dir, "SOFTWARE"), [
        (BS.join(["Microsoft", "Windows NT", "CurrentVersion"]),
         {"ProductName": sz("Windows 11 Pro")}),
    ])
    ops = [(PUTTY, {"HostName": sz("10.0.0.5")}),
           (ACCOUNTS + BS + "Personal", personal_values()),
           (ACCOUNTS + BS + "Business1", business1_values())]
    if with_business2:
        ops.append((ACCOUNTS + BS + "Business2", business2_values()))
    build_hive(os.path.join(hive_dir, "Users", OPS_USER, "NTUSER.DAT"), ops)
    build_hive(os.path.join(hive_dir, "Users", RECEPTION_USER, "NTUSER.DAT"), [
        (PUTTY, {"HostName": sz("10.0.0.6")}),
        # OneDrive installed and never signed in: the key, no account under it
        (BS.join(["Software", "Microsoft", "OneDrive"]),
         {"Version": sz("25.194.1005.0001")}),
    ])
