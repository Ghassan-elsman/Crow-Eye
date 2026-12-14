"""The program a browser runs as, from the label Browser_Claw gives it (2026-11-12).

Browser_Claw labels a profile by its vendor ("Edge", "Opera GX", "Brave"). An
event's ``app_name`` is the PROGRAM, the way every other rule writes it (the
executable's name without ".exe", as description.app_display_name gives it):
the program filter lists one "msedge" rather than "msedge" and "Edge", and the
full edition's attribution reads SRUM's input record for msedge.exe - with the label it
looked for edge.exe, which no machine runs, and decided nothing.

Only labels whose executable is known are mapped; any other label is kept as
it is (an unknown Electron app's label is usually its executable's name).
"""

# Browser_Claw label (lower case) -> executable name without ".exe".
BROWSER_PROGRAMS = {
    "chrome": "chrome", "chrome beta": "chrome", "chrome dev": "chrome",
    "chrome sxs": "chrome", "chrome for testing": "chrome", "chromium": "chrome",
    "edge": "msedge", "edge beta": "msedge", "edge dev": "msedge", "edge canary": "msedge",
    "brave": "brave", "brave beta": "brave",
    "vivaldi": "vivaldi",
    "opera": "opera", "opera gx": "opera", "opera crypto": "opera",
    "yandex": "browser", "coccoc": "browser",
    "naver whale": "whale", "comodo dragon": "dragon", "360 chrome": "360chrome",
    "firefox": "firefox", "tor browser": "firefox", "librewolf": "librewolf",
    "waterfox": "waterfox", "pale moon": "palemoon", "seamonkey": "seamonkey",
    "internet explorer": "iexplore",
    # Electron and WebView2 apps Browser_Claw labels by name.
    "vs code": "Code", "microsoft teams": "Teams", "microsoft teams (new)": "ms-teams",
    "github desktop": "GitHubDesktop", "g hub": "lghub",
}


_NOT_BROWSERS = ("vs code", "microsoft teams", "microsoft teams (new)", "github desktop", "g hub")
# The browsers' own program files (lower case, ".exe"): a person's program
# wherever it runs (round UBA-R4, revision 9, ruling 1: "seen using")
BROWSER_EXES = frozenset(v.lower() + ".exe" for k, v in BROWSER_PROGRAMS.items() if k not in _NOT_BROWSERS)


def browser_program(label) -> str:
    """'Edge' -> 'msedge'; an unknown label is returned unchanged ('' for none)."""
    text = str(label or "").strip()
    return BROWSER_PROGRAMS.get(text.lower(), text)
