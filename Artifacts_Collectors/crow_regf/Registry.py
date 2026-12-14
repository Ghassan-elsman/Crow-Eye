r"""python-registry's method shapes over crow_regf, so callers move with small diffs.

    reg = Registry.Registry(path)             # replay=True by default
    key = reg.open("Microsoft\\Windows")      # case-insensitive
    key.name(), key.path(), key.timestamp(), key.subkeys(), key.subkey(name)
    key.values(), key.value(name), key.values_number(), key.subkeys_number()
    value.name(), value.value(), value.value_type(), value.raw_data()

Where it deliberately differs from python-registry, because
python-registry was wrong there:

* the default value is named "" (as winreg names it); value("(default)") still
  finds it, unless a value is literally named "(default)";
* open(), subkey() and value() match case-insensitively, by Windows' rules;
* value_type() is the full 32-bit type (python-registry kept 12 bits);
* value() is winreg's decoding (crow_regf.decode_data);
* timestamp() is naive UTC floored to the microsecond, as utils/time_utils
  reads a FILETIME (python-registry rounds half to even), and None for a
  FILETIME past the year 9999;
* a dirty hive is read as its transaction logs leave it.
"""

import datetime

from . import RegistryParse
from .hive import KeyNotFound, ValueNotFound, open_hive, HiveError

RegNone = 0x0000
RegSZ = 0x0001
RegExpandSZ = 0x0002
RegBin = 0x0003
RegDWord = 0x0004
RegBigEndian = 0x0005
RegLink = 0x0006
RegMultiSZ = 0x0007
RegResourceList = 0x0008
RegFullResourceDescriptor = 0x0009
RegResourceRequirementsList = 0x000A
RegQWord = 0x000B
RegFileTime = 0x0010

_TYPE_NAMES = {
    RegNone: "RegNone", RegSZ: "RegSZ", RegExpandSZ: "RegExpandSZ", RegBin: "RegBin",
    RegDWord: "RegDWord", RegBigEndian: "RegBigEndian", RegLink: "RegLink",
    RegMultiSZ: "RegMultiSZ", RegResourceList: "RegResourceList",
    RegFullResourceDescriptor: "RegFullResourceDescriptor",
    RegResourceRequirementsList: "RegResourceRequirementsList", RegQWord: "RegQWord",
    RegFileTime: "RegFileTime",
}

# python-registry gave 1601-01-01 for a zero FILETIME; kept, so a caller that
# formats timestamp() does not meet a None it never met before. A FILETIME
# past the year 9999 is not that: it is no time at all, and gives None.
_FILETIME_EPOCH = datetime.datetime(1601, 1, 1)


class RegistryKeyNotFoundException(RegistryParse.RegistryStructureDoesNotExist, KeyNotFound):
    """No key at that path."""


class RegistryValueNotFoundException(RegistryParse.RegistryStructureDoesNotExist, ValueNotFound):
    """No value of that name."""


class RegistryValue(object):

    def __init__(self, value):
        self._value = value

    def name(self):
        return self._value.name

    def value_type(self):
        return self._value.type

    def value_type_str(self):
        return _TYPE_NAMES.get(self._value.type, "0x%x" % self._value.type)

    def value(self):
        return self._value.data

    def raw_data(self):
        return self._value.raw

    @property
    def core(self):
        """The crow_regf.Value underneath."""
        return self._value


class RegistryKey(object):

    def __init__(self, key, root_name):
        self._key = key
        self._root_name = root_name

    def __repr__(self):
        return "<crow_regf.Registry.RegistryKey %r>" % (self.path(),)

    def name(self):
        return self._key.name

    def path(self):
        """The root's name first, then the path, as python-registry gave it."""
        path = self._key.path
        return self._root_name + "\\" + path if path else self._root_name

    def timestamp(self):
        moment = self._key.timestamp
        if moment is None:
            return _FILETIME_EPOCH if self._key.timestamp_raw == 0 else None
        return moment.replace(tzinfo=None)

    def subkeys(self):
        return [RegistryKey(k, self._root_name) for k in self._key.subkeys()]

    def subkey(self, name):
        try:
            return RegistryKey(self._key.subkey(name), self._root_name)
        except KeyNotFound:
            raise RegistryKeyNotFoundException(self.path() + "\\" + name)

    def find_key(self, path):
        key = self
        for part in path.split("\\"):
            if part:
                key = key.subkey(part)
        return key

    def values(self):
        return [RegistryValue(v) for v in self._key.values()]

    def value(self, name):
        try:
            return RegistryValue(self._key.value(name))
        except ValueNotFound:
            raise RegistryValueNotFoundException(self.path() + " : " + name)

    def values_number(self):
        return len(self._key.values())

    def subkeys_number(self):
        return len(self._key.subkeys())

    @property
    def core(self):
        """The crow_regf.Key underneath."""
        return self._key


class Registry(object):

    def __init__(self, path, replay=True):
        try:
            self._hive = open_hive(path, replay=replay)
        except HiveError as exc:
            raise RegistryParse.ParseException(str(exc)) from exc
        self._root_name = self._hive.root.name

    def root(self):
        return RegistryKey(self._hive.root, self._root_name)

    def open(self, path):
        try:
            key = self._hive.key(path)
        except KeyNotFound:
            raise RegistryKeyNotFoundException(path)
        return RegistryKey(key, self._root_name)

    def close(self):
        self._hive.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        # Hive.__exit__ closes, and never lets a failing close replace an
        # error raised in the with-body.
        return self._hive.__exit__(*exc)

    @property
    def hive(self):
        """The crow_regf.Hive underneath."""
        return self._hive
