"""One function that takes known secret patterns out of a command line, and keeps the evidence.

A process's command line is evidence (what ran, against what, how), and it
also carries passwords, tokens, keys and connection strings typed on it. The
`redacted` mode of the process snapshot (Artifacts_Collectors/Process_Claw.py,
setting `processes_command_lines`) stores exactly what this function returns,
and nothing else may keep a copy of the original.

The rules existed twice before, in the Sentinel agent: `procfoot.command_text`
(flag rules, capped at 500 characters) and the log `Redactor` (value
patterns). A second copy drifts, so this is the one shared function (design
RAM-TRIAGE-0248 2.6).

EVIDENCE FIRST. A forensics tool must not falsify what it records, so:
  * an ordinary command line comes back byte-identical;
  * a switch is never taken for a value - a value never starts with a dash;
  * a tool's own rule binds only to the tool's image token (the name,
    `.exe` optional, followed by a space, a quote or the end of the line -
    never a folder of the same name), and only up to the next `&`, `|` or
    `;`, where the next command begins;
  * an unquoted value ends at a quote, so the quote that opened a
    `powershell -c "..."` text stays.

A flag starts with `-`, `--`, `/`, or an en dash, em dash or horizontal bar
(U+2013, U+2014, U+2015; single or doubled), which PowerShell also reads as
a dash. Its value follows `:`, `=` or any white space (a TAB, an NBSP).

Known secret patterns are replaced, in this order:

  1. PEM blocks go whole.
  2. The text given to PowerShell's `ConvertTo-SecureString` (its switches
     before the text are skipped and kept) and the password given to
     `[Net.NetworkCredential]::new` / `New-Object ...NetworkCredential`.
  3. The password flags of known tools, only after that tool's image:
     PsExec/PAExec `-p` or `/p`, sqlcmd/osql/bcp `-P` or `/P` (also
     attached, `-P<pw>`), sshpass `-p` (also `-p<pw>`), `docker login -p`,
     winrs `-p:`, xfreerdp/wfreerdp `/p:`, mysql/mariadb and 7-Zip/RAR
     `-p<pw>`, schtasks `/rp` and `/p`, OpenSSL `-k`, curl `-u` / `--user`
     (`u:<pw>`, the user stays; a quoted `"u:<pw>"` goes whole). A flag
     inside a quote opened after the image (a schtasks `/tr "..."` action,
     the task's own command line) is not the tool's and stays; a quoted
     value right after the tool's own flag still goes.
  4. Generic password flags: `pw`, `pwd`; `pass` with `:` or `=` only
     (`-pass 1` is ffmpeg's pass number); OpenSSL's `pass:<pw>`; `--auth`
     flags given `user:<pw>`; NTLM / RC4 / AES key flags (`/ntlm:<hex>`);
     impacket's `-hashes <LM>:<NT>` (both halves).
  5. procfoot's flag rules, WITHOUT its 500-character cap: a flag naming
     token, password, passwd, secret, passphrase, key or credential keeps its
     name and loses its value; a quoted value goes whole.
  6. `-EncodedCommand <base64>` (and `-enc`, `-ec`, any `-enco...` prefix):
     replaced by its length and the SHA-256 of the base64 text as written
     (UTF-8 bytes, lower-case hex), so a copy found elsewhere still matches.
     `-e` and `-en` count only after `powershell` / `pwsh`, before any
     `-File` / `-Command` (whose arguments belong to the script), and only
     for 8+ characters that decode as UTF-16LE base64.
  7. Connection strings: `Password=`, `Pwd=`, `AccountKey=`,
     `SharedAccessSignature=` masked whole (inside a quoted string a value
     runs to the next `;`; `{...}` and `'...'` go whole; outside quotes it
     stops at `;`, `&`, a quote or a space, so a URL query keeps its other
     parameters). `Server=`, `Database=`, `AccountName=` ... stay.
  8. Bearer and basic credentials.
  9. URLs: the password in user-info (to the LAST `@`), user-info with no
     colon of 16+ characters (a token as user name; a long real user name is
     masked too, accepted), an Azure SAS `sig=`.
 10. Tokens by their shape: JWTs, Slack `xox?-`, GitHub `gh?_`,
     `github_pat_`, GitLab `glpat-`.
 11. The log Redactor's value patterns: `name=value` / `name: value` secrets
     (a fixed enum or boolean value - clear, yes, no, true, false, on, off,
     none, ask, accept-new, 0, 1, any case - is evidence and stays:
     `key=clear`, `StrictHostKeyChecking=no`), hex of 65+ characters, base64
     of 40+ with upper, lower and digits.

NOT CAUGHT, by ruling:
  * positional passwords (`net use \\\\srv\\c$ /user:u <pw>`,
    `net user bob <pw> /add`);
  * a known tool renamed (`ps.exe -u a -p <pw>`) or run by its 8.3 short
    name (`PSEXEC~1.EXE -p <pw>`): the rule binds to the tool's own name;
  * a password that starts with `-` or `(` (`--password -Xy9`): a value
    never starts with a dash or `(`, so a switch is never taken for a value,
    and such a password reads as a switch or an expression.
Nothing in the line tells such a value apart from any other argument. The
`redacted` mode promises the patterns above, not that every password goes;
`off` reads no command line at all.

A 64-character hex digest stays: it is evidence (a hash a tool was told to
expect), and the long-hex rule starts at 65. Everything already masked reads
`[redacted]` and is left alone, so redacting twice changes nothing.
"""
import base64
import binascii
import hashlib
import re

REDACTED = "[redacted]"

# The log Redactor's secret words (sentinel_shared/logrec.py SECRET_WORDS,
# itself from the desktop's utils/custody.py).
SECRET_WORDS = ("key", "token", "secret", "password", "passphrase", "credential", "auth")

_DASHES = "\\-\u2013\u2014\u2015"
DASH = "(?:[%s]{1,2})" % _DASHES                         # -, --, en/em dash, bar, doubled
FLAG = "(?:%s|/)" % DASH
_TOKEN_START = r"(?<![^\s\"'(])"                           # a flag begins an argument
_SEP = r"[:=\s]+"
# A flag's value: quoted whole, or one argument that is not a switch (never
# starts with a dash), not an expression `(`, not already masked, and ends at
# white space or a quote.
_BARE = r"(?![%s(]|\[redacted\])[^\s\"']+" % _DASHES
_VALUE = r"(\"[^\"]*\"|'[^']*'|%s)" % _BARE

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]+-----.*?(?:-----END [A-Z0-9 ]+-----|$)", re.S)

_SECURE_STRING = re.compile(
    r"(?i)(\bConvertTo-SecureString(?:\s+%s\w+)*\s+)(\"[^\"]*\"|'[^']*'|(?![%s($\[]|\[redacted\])[^\s)\"';]+)"
    % (DASH, _DASHES))
_NETWORK_CREDENTIAL = re.compile(
    r"(?i)(NetworkCredential\]?(?:::new)?\s*(?:\(|%sArgumentList\s+)\s*(?:\"[^\"]*\"|'[^']*')\s*,\s*)"
    r"(\"|')((?:(?!\2).)*)\2" % DASH)


def _program(*names):
    """A program's image token: the name, `.exe` optional, at the start, after
    white space, a quote or a path separator, and followed by white space, a
    quote or the end. `_images` drops a folder of that name."""
    return re.compile(r"(?i)(?:^|(?<=[\s\"'\\/]))(?:%s)(?:\.exe)?(?=[\s\"']|$)" % "|".join(names))


def _images(program, text):
    """Each image token of `program` in `text`: (match, where its arguments
    begin, where its command ends).

    A name after a path separator is the image only as the last part of the
    path: inside a quoted path (`"C:\\...\\MySQL\\MySQL Workbench 8.0\\..."`)
    it must close the quote, since a space does not end a quoted path.

    The command ends at `&`, `|` or `;` (where the next command begins), or at
    the quote that opened the text it sits in (`powershell -c "psexec ..."`).
    A quote opened after the image holds a value, and what is inside it does
    not end the command."""
    for found in program.finditer(text):
        outer = text.count('"', 0, found.start()) % 2 == 1
        after = text[found.end():found.end() + 1]
        if outer and found.start() and text[found.start() - 1] in "\\/" and after != '"':
            continue
        if outer and after == '"':
            # a quoted image path ("C:\...\powershell.exe"): the quote
            # closes the path and its arguments follow unquoted
            yield found, found.end() + 1, _command_end(text, found.end() + 1, False)
        else:
            yield found, found.end(), _command_end(text, found.end(), outer)


def _command_end(text, i, outer):
    inner, n = None, len(text)
    while i < n:
        c = text[i]
        if inner:
            if c == inner:
                inner = None
        elif c in "&|;" or (c == '"' and outer):
            return i
        elif c in "\"'":
            inner = c
        i += 1
    return n


# `docker login` (not `docker run -p 8080:80`).
_DOCKER_LOGIN = re.compile(r"(?i)(?:^|(?<=[\s\"'\\/]))docker(?:\.exe)?\s+login(?=[\s\"']|$)")
# A quoted user:password after curl's -u / --user goes whole: the quote
# keeps no boundary between the user and a password with a space in it.
_CURL_USER = r"(%s(?:%s[uU]\s*|%s(?:user|proxy-user)(?:=|\s+)))" % (_TOKEN_START, DASH, DASH)

# (the program, a flag rule applied only in its command[, the replacement]).
# Group 1 is kept.
_TOOL_RULES = (
    (_program("psexec", "psexec64", "paexec"),
     re.compile(r"(?i)(%s%sp%s)%s" % (_TOKEN_START, FLAG, _SEP, _VALUE))),
    # sshpass, sqlcmd, osql and bcp also take the value attached (-pX, -PX)
    (_program("sshpass"),
     re.compile(r"(%s%sp[:=\s]*)%s" % (_TOKEN_START, DASH, _VALUE))),
    (_program("sqlcmd", "osql", "bcp"),
     re.compile(r"(%s%sP[:=\s]*)%s" % (_TOKEN_START, FLAG, _VALUE))),
    (_DOCKER_LOGIN,
     re.compile(r"(%s%sp%s)%s" % (_TOKEN_START, DASH, _SEP, _VALUE))),
    (_program("winrs"),
     re.compile(r"(?i)(%s%s(?:p|pw|password):)%s" % (_TOKEN_START, FLAG, _VALUE))),
    (_program("xfreerdp", "wfreerdp", "xfreerdp3", "sdl-freerdp"),
     re.compile(r"(?i)(%s/p:)%s" % (_TOKEN_START, _VALUE))),
    (_program("mysql", "mysqldump", "mysqladmin", "mysqlimport", "mysqlcheck", "mysqlshow", "mariadb",
              "mariadb-dump", "7z", "7za", "7zr", "7zg", "rar", "unrar", "winrar"),
     re.compile(r"(%s-p)(?![%s]|\[redacted\])([^\s\"']+)" % (_TOKEN_START, _DASHES))),
    (_program("schtasks"),
     re.compile(r"(?i)(%s/r?p%s)%s" % (_TOKEN_START, _SEP, _VALUE))),
    (_program("openssl"),
     re.compile(r"(%s%sk%s)%s" % (_TOKEN_START, DASH, _SEP, _VALUE))),
    (_program("curl"),
     re.compile(_CURL_USER + r"(\"[^\"]*:[^\"]*\"|'[^']*:[^']*')"), lambda m: _quoted_mask(m)),
    (_program("curl"),
     re.compile(r"(%s(?:%s[uU]\s*|%s(?:user|proxy-user)(?:=|\s+))[\"']?[^\s:\"'=]+:)"
                r"(?![%s]|\[redacted\])([^\s\"']+)" % (_TOKEN_START, DASH, DASH, _DASHES))),
)

# impacket's -hashes LM:NT (or :NT): both halves go.
_HASHES = re.compile(r"(?i)(%s%shashes%s)([0-9a-f]{0,32}:[0-9a-f]{32})(?![0-9a-f])" % (_TOKEN_START, DASH, _SEP))

# A fixed enum or boolean value is evidence (`key=clear`,
# `StrictHostKeyChecking=no`), never a secret.
_ENUM_VALUE = r"(?:clear|yes|no|true|false|on|off|none|ask|accept-new|0|1)"

_GENERIC_PW = re.compile(r"(?i)(%s%s(?:pwd?%s|pass[:=]))%s" % (_TOKEN_START, FLAG, _SEP, _VALUE))
_OPENSSL_PASS = re.compile(r"(?i)((?<![\w/%s])pass:)(?!\[redacted\])([^\s\"']+)" % _DASHES)
_AUTH_USER_PASS = re.compile(
    r"(?i)(%s%s[\w-]*auth[\w-]*(?:\s+|=)[\"']?[^\s:\"'=]+:)(?![%s]|\[redacted\])([^\s\"']+)"
    % (_TOKEN_START, DASH, _DASHES))
_KEY_HASH = re.compile(r"(?i)(%s%s(?:ntlm|rc4|aes128|aes256):)([0-9a-f]{32,64})(?![0-9a-f])"
                       % (_TOKEN_START, FLAG))

# procfoot._SECRET_ARG, without its cap.
_SECRET_ARG = re.compile(
    r"(?i)(%s%s[\w-]*(?:token|password|passwd|secret|passphrase|key|credential)[\w-]*%s)%s"
    % (_TOKEN_START, FLAG, _SEP, _VALUE))

# PowerShell takes any unambiguous prefix of -EncodedCommand.
_B64_ARG = r"\s+)([\"']?)([A-Za-z0-9+/]{%d,}={0,2})\2(?=[\s\"']|$)"
_ENCODED = re.compile(
    r"(?i)%s(%s(?:ec|enc(?:o(?:d(?:e(?:d(?:c(?:o(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?)?)?)?)?)?)?)"
    % (_TOKEN_START, FLAG) + _B64_ARG % 4)
_POWERSHELL = _program("powershell", "pwsh")
_ENCODED_SHORT = re.compile(r"(?i)%s(%sen?" % (_TOKEN_START, FLAG) + _B64_ARG % 8)
# -File / -Command (and their prefixes): what follows belongs to the script.
_FILE_OR_COMMAND = re.compile(
    r"(?i)%s%s(?:f(?:i(?:l(?:e)?)?)?|c|com(?:m(?:a(?:n(?:d)?)?)?)?)(?=\s|$)" % (_TOKEN_START, FLAG))

_CONN_KEYS = ("password", "pwd", "accountkey", "sharedaccesssignature")
_QUOTED = re.compile(r"\"([^\"]*)\"")
_CONN = re.compile(r"(?i)\b(password|pwd|accountkey)(\s*=\s*)"
                   r"(?:\{[^}]*\}+|'[^']*'|(?!\[redacted\])[^;&\"'\s]+)")
_CONN_SAS = re.compile(r"(?i)\b(sharedaccesssignature)(\s*=\s*)(?!\[redacted\])[^;\"'\s]+")

_BEARER = re.compile(r"(?i)\b(bearer)\s+(?!\[redacted\])[A-Za-z0-9._~+/=-]+")
_BASIC = re.compile(r"(?i)\b(basic)\s+(?!\[redacted\])[A-Za-z0-9+/]{8,}={0,2}")
_URL = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/?#\s\"'<>]+)")
_SAS_SIG = re.compile(r"(?i)([?&]sig=)(?!\[redacted\])[^&\s\"'#;]+")

_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_PREFIXED_TOKENS = re.compile(
    r"\b(xox[abprs]-|gh[pousr]_|github_pat_|glpat-)(?!\[redacted\])[A-Za-z0-9_-]{10,}")

_NAME = r"(?i)(\b[A-Za-z_]*(?:%s)[A-Za-z_]*)" % "|".join(SECRET_WORDS)
_SEPARATOR = r"([\"']?\s*[:=]\s*)"
_NAMED_QUOTED = re.compile(_NAME + _SEPARATOR + r"([\"'])(?!%s\3)((?:(?!\3).)*)\3" % _ENUM_VALUE)
# The value of a named secret, unless it is already masked, a fixed enum or
# boolean value, or the scheme word of a credential the bearer / basic rules
# have just masked (`Authorization: Bearer [redacted]` keeps saying what it was).
_NAMED_END = r"[^\s\"',;&)}\]]"
_NAMED = re.compile(_NAME + _SEPARATOR +
                    r"(?![\"']|\[redacted\]|(?:bearer|basic)\s|%s(?!%s))(%s+)" % (_ENUM_VALUE, _NAMED_END, _NAMED_END))
_LONG_HEX = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{65,}(?![0-9A-Fa-f])")
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=_-])")

# Names that DESCRIBE a secret without holding one (logrec DESCRIPTIVE_SUFFIXES).
_DESCRIPTIVE_SUFFIXES = ("_protection", "_name", "_provider", "_id", "_ids", "_hash")


def _keep_flag(match):
    return match.group(1) + REDACTED


def _quoted_mask(match):
    """group 1 kept, then the value masked with its quotes kept."""
    value = match.group(2)
    quote = value[0] if value[:1] in ("'", '"') else ""
    return match.group(1) + quote + REDACTED + quote


def _credential(match):
    return match.group(1) + match.group(2) + REDACTED + match.group(2)


def _in_scope(program, rule, repl, text):
    """`rule` applied after each image token of `program`, up to the end of
    that command (`_images`)."""
    out, pos = [], 0
    for found, begin, stop in list(_images(program, text)):
        if found.start() < pos:
            continue
        args = text[begin:stop]

        def one(match, args=args):
            # A flag inside a quote opened after the image belongs to the
            # quoted text (a schtasks /tr action is the task's own command
            # line), not to this tool: it stays as written.
            if args.count('"', 0, match.start()) % 2:
                return match.group(0)
            return repl(match)

        out.append(text[pos:begin])
        out.append(rule.sub(one, args))
        pos = stop
    out.append(text[pos:])
    return "".join(out)


def _named(match, value):
    if match.group(1).lower().endswith(_DESCRIPTIVE_SUFFIXES):
        return match.group(0)
    return value


def _encoded(match):
    b64 = match.group(3)
    digest = hashlib.sha256(b64.encode("utf-8")).hexdigest()
    return "%s[redacted base64 length %d sha256 %s]" % (match.group(1), len(b64), digest)


def _utf16_base64(text):
    try:
        raw = base64.b64decode(text, validate=True)
        if not raw or len(raw) % 2:
            return False
        raw.decode("utf-16-le")
        return True
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return False


def _encoded_short(match):
    """PowerShell's `-e` / `-en`: an encoded command only when the text is
    UTF-16LE base64 (what -EncodedCommand takes); anything else stays."""
    return _encoded(match) if _utf16_base64(match.group(3)) else match.group(0)


def _powershell_short_flags(text):
    """-e / -en after powershell or pwsh, before any -File / -Command."""
    out, pos = [], 0
    for found, begin, stop in list(_images(_POWERSHELL, text)):
        if found.start() < pos:
            continue
        script = _FILE_OR_COMMAND.search(text, begin, stop)
        cut = script.start() if script else stop
        out.append(text[pos:begin])
        out.append(_ENCODED_SHORT.sub(_encoded_short, text[begin:cut]))
        pos = cut
    out.append(text[pos:])
    return "".join(out)


def _connection_string(segment):
    """A quoted `key=value;...` string with the secret keys' values masked
    whole: a value runs to the next `;`, or is `{...}` / `'...'`."""
    out, pos, n = [], 0, len(segment)
    while pos < n:
        eq = segment.find("=", pos)
        semi = segment.find(";", pos)
        if eq < 0 or (0 <= semi < eq):
            end = n if semi < 0 else semi + 1
            out.append(segment[pos:end])
            pos = end
            continue
        key = segment[pos:eq]
        vstart = eq + 1
        if vstart < n and segment[vstart] == "{":
            close = vstart + 1
            while True:
                close = segment.find("}", close)
                if close < 0:
                    close = n - 1
                    break
                if segment[close + 1:close + 2] == "}":
                    close += 2
                    continue
                break
            vend = close + 1
        elif vstart < n and segment[vstart] == "'":
            close = segment.find("'", vstart + 1)
            vend = n if close < 0 else close + 1
        else:
            vend = segment.find(";", vstart)
            vend = n if vend < 0 else vend
        value = segment[vstart:vend]
        if key.strip().lower() in _CONN_KEYS and value.strip():
            value = REDACTED
        out.append(key + "=" + value)
        pos = vend
    return "".join(out)


def _quoted_connection_strings(match):
    inner = match.group(1)
    if ";" not in inner or "=" not in inner:
        return match.group(0)
    return '"' + _connection_string(inner) + '"'


def _url(match):
    scheme, authority = match.group(1), match.group(2)
    if "@" not in authority:
        return match.group(0)
    userinfo, host = authority.rsplit("@", 1)
    if ":" in userinfo:
        user, password = userinfo.split(":", 1)
        if password and password != REDACTED:
            userinfo = user + ":" + REDACTED
    elif len(userinfo) >= 16:
        userinfo = REDACTED                  # a token used as the user name
    return scheme + userinfo + "@" + host


def _base64_like(match):
    text = match.group(0)
    if re.match(r"^[0-9A-Fa-f]+$", text):
        return text                         # hex: the hex rule decides
    if re.search(r"[A-Z]", text) and re.search(r"[a-z]", text) and re.search(r"[0-9]", text):
        return REDACTED
    return text


def redact_command_line(text):
    """`text` with the known secret patterns above replaced; None stays None."""
    if not isinstance(text, str) or not text:
        return text
    text = _PEM.sub(REDACTED, text)
    text = _SECURE_STRING.sub(_quoted_mask, text)
    text = _NETWORK_CREDENTIAL.sub(_credential, text)
    for program, rule, *repl in _TOOL_RULES:
        text = _in_scope(program, rule, repl[0] if repl else _keep_flag, text)
    text = _GENERIC_PW.sub(_keep_flag, text)
    text = _OPENSSL_PASS.sub(_keep_flag, text)
    text = _AUTH_USER_PASS.sub(_keep_flag, text)
    text = _KEY_HASH.sub(_keep_flag, text)
    text = _HASHES.sub(_keep_flag, text)
    text = _SECRET_ARG.sub(_keep_flag, text)
    text = _ENCODED.sub(_encoded, text)
    text = _powershell_short_flags(text)
    text = _QUOTED.sub(_quoted_connection_strings, text)
    text = _CONN.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)
    text = _CONN_SAS.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)
    text = _BEARER.sub(lambda m: m.group(1) + " " + REDACTED, text)
    text = _BASIC.sub(lambda m: m.group(1) + " " + REDACTED, text)
    text = _URL.sub(_url, text)
    text = _SAS_SIG.sub(lambda m: m.group(1) + REDACTED, text)
    text = _JWT.sub(REDACTED, text)
    text = _PREFIXED_TOKENS.sub(lambda m: m.group(1) + REDACTED, text)
    text = _NAMED_QUOTED.sub(lambda m: _named(m, m.group(1) + m.group(2) + m.group(3) + REDACTED + m.group(3)),
                             text)
    text = _NAMED.sub(lambda m: _named(m, m.group(1) + m.group(2) + REDACTED), text)
    text = _LONG_HEX.sub(REDACTED, text)
    text = _BASE64.sub(_base64_like, text)
    return text
