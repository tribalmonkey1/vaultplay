"""Steamworks common redistributable depots shared by the app and CLI."""
import logging
import re
import subprocess

log = logging.getLogger(__name__)

# https://steamdb.info/app/228980/depots/
# Winetricks offers 4.7.1 for the Framework 4.7 series and no XNA 3.0 verb.
KNOWN_REDIST_DEPOTS = {
    228981: ["vcrun2005"],
    228982: ["vcrun2008"],
    228983: ["vcrun2010"],
    228984: ["vcrun2012"],
    228985: ["vcrun2013"],
    228986: ["vcrun2015"],
    228987: ["vcrun2017"],
    228988: ["vcrun2019"],
    228989: ["vcrun2022"],
    228990: ["d3dx9", "d3dx10", "d3dcompiler_47"],
    229000: ["dotnet35"], 229001: ["dotnet35"],
    229002: ["dotnet40"], 229003: ["dotnet40"],
    229004: ["dotnet452"], 229005: ["dotnet46"],
    229006: ["dotnet471"], 229007: ["dotnet48"],
    229011: ["xna31"], 229012: ["xna40"],
    229020: ["openal"],
    229030: ["physx"], 229031: ["physx"], 229032: ["physx"], 229033: ["physx"],
}


def depot_verbs(depots):
    verbs = []
    for key, fields in depots.items():
        if not isinstance(fields, dict) or str(fields.get("depotfromapp")) != "228980":
            continue
        if str(key).isdigit():
            verbs.extend(KNOWN_REDIST_DEPOTS.get(int(key), ()))
    return list(dict.fromkeys(verbs))


_TOKEN = re.compile(r'\s*("(?:[^"\\]|\\.)*"|[{}])')


def parse_redist_depots(output):
    """Read the depots block. An incomplete or missing block is a failed lookup."""
    start = re.search(r'"depots"\s*\{', output or "")
    if not start:
        return None
    pos = start.end()
    depots = {}
    stack = [depots]
    key = None
    while stack:
        token = _TOKEN.match(output, pos)
        if not token:
            return None
        pos = token.end()
        value = token[1]
        if value == "}":
            if key is not None:
                return None
            stack.pop()
        elif value == "{":
            if key is None:
                return None
            child = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif key is None:
            key = value[1:-1]
        else:
            stack[-1][key] = value[1:-1]
            key = None
    return depot_verbs(depots)


def query_steamcmd(app_id, steamcmd, timeout=30):
    if not steamcmd:
        return None
    try:
        result = subprocess.run(
            [steamcmd, "+login", "anonymous", "+app_info_update", "1",
             "+app_info_print", str(app_id), "+quit"],
            capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            return None
        verbs = parse_redist_depots(result.stdout)
        if verbs is None:
            log.warning("Incomplete SteamCMD data for app %s", app_id)
        return verbs
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        log.warning("SteamCMD lookup failed for app %s: %s", app_id, exc)
        return None
