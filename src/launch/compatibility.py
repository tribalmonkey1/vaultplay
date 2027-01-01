"""Private, on-device matching against the sample already fetched by ProtonDB."""
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import shlex

import db
from launch import launch_options as lo
from launch import protondb

# Only identifiers from this catalog are retained. Never import or execute a report's command.
SWITCHES = {s.key: s for s in (*lo.PROTON_SWITCHES, *lo.GRAPHICS_SWITCHES)
            if s.key not in ("proton_log", "disable_dxvk_logs")}
LABELS = {key: s.label for key, s in SWITCHES.items()}
LABELS.update(gamemode="GameMode", mangohud="MangoHud", fsr="Fullscreen FSR",
              use_wined3d="Use WineD3D", large_address_aware="Large address aware",
              disable_sync="Disable Fsync and Esync")
# These fixed literals can be staged in the existing advanced fields, with confirmation.
ENV = {"wayland": "PROTON_ENABLE_WAYLAND=1", "sdl": "PROTON_USE_SDL=1",
       "no_upload": "VKD3D_CONFIG=no_upload_hvv"}
ARGS = {"skip_launcher": "--launcher-skip", "skip_intro": "--intro-skip",
        "skip_start": "--skipStartScreen", "skip_intro_short": "-skipintro"}
LABELS.update(ENV)
LABELS.update(ARGS)
ASSIGNMENTS = {f"{s.variable}={s.value}": k for k, s in SWITCHES.items()}
ASSIGNMENTS.update({v: k for k, v in ENV.items()})
ASSIGNMENTS.update({"PROTON_USE_WINED3D=1": "use_wined3d",
                    "PROTON_FORCE_LARGE_ADDRESS_AWARE=1": "large_address_aware",
                    "WINE_FULLSCREEN_FSR=1": "fsr", "MANGOHUD=1": "mangohud"})
RESULTS = ("Works", "Works with issues", "Failed")
LEVELS = ("Other hardware", "Same GPU vendor", "Same GPU vendor and CPU family",
          "Same GPU series", "Same GPU model", "Same GPU model and CPU family")


def _text(value, limit=120):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def recognized_options(raw):
    if not isinstance(raw, str) or len(raw) > 2048:
        return []
    try:
        tokens = shlex.split(raw)
    except ValueError:
        return []
    cut = tokens.index("%command%") if "%command%" in tokens else len(tokens)
    prefix = set(tokens[:cut])
    keys = {ASSIGNMENTS[t] for t in prefix if t in ASSIGNMENTS}
    if "gamemoderun" in prefix:
        keys.add("gamemode")
    if "mangohud" in prefix:
        keys.add("mangohud")
    if {"PROTON_NO_ESYNC=1", "PROTON_NO_FSYNC=1"} <= prefix:
        keys.add("disable_sync")
    keys.update(k for k, flag in ARGS.items() if flag in tokens[cut + 1:])
    return sorted(keys)


def summarize(reports):
    """Keep the latest report per contributor, without names, IDs, shell text or free-form notes."""
    rows, seen = [], set()
    for report in reports[:40]:
        if not isinstance(report, dict):
            continue
        a = report.get("responses", report)
        if not isinstance(a, dict):
            continue
        contributor = report.get("contributor")
        uid = contributor.get("id") if isinstance(contributor, dict) else None
        if uid:
            if str(uid) in seen:
                continue
            seen.add(str(uid))
        d = report.get("device")
        d = d if isinstance(d, dict) else {}
        inferred = d.get("inferred")
        spec = inferred.get("steam") if isinstance(inferred, dict) else None
        if not isinstance(spec, dict):
            spec = d
        failed = protondb.failed_report(report, a)
        confirmed = any(str(a.get(k, "")).lower() in ("yes", "true", "works")
                        for k in ("verdict", "startsPlay", "works", "isSuccess"))
        faults = [k.removesuffix("Faults") for k, v in a.items()
                  if k in ("audioFaults", "graphicalFaults", "inputFaults", "performanceFaults",
                           "saveGameFaults", "significantBugs", "stabilityFaults", "windowingFaults")
                  and str(v).lower() in ("yes", "true")]
        outcome = "Failed" if failed else ("Works with issues" if faults else "Works") if confirmed else "Unknown"
        try:
            date = datetime.fromtimestamp(int(report.get("timestamp")), timezone.utc).date().isoformat()
        except (ValueError, TypeError, OSError, OverflowError):
            date = ""
        rows.append({**{k: _text(spec.get(k)) for k in ("gpu", "cpu", "gpuDriver", "kernel", "os", "ram")},
                     "device": _text(d.get("hardwareType")), "date": date,
                     "layer": protondb._reported_layer(a), "result": outcome, "issues": faults,
                     "options": recognized_options(a.get("launchOptions"))})
    return rows


def hardware():
    cpu = ""
    try:
        cpu = next((l.split(":", 1)[1].strip() for l in Path("/proc/cpuinfo").read_text().splitlines()
                    if l.startswith("model name") and ":" in l), "")
    except OSError:
        pass
    try:
        distro = platform.freedesktop_os_release().get("PRETTY_NAME", "")
    except OSError:
        distro = ""
    gpus = [dict(g) for g in lo.detect_gpus()]
    # The sysfs fallback returns PCI addresses. The NVIDIA driver can supply the model.
    for gpu in gpus:
        if gpu["vendor"] == "nvidia" and re.fullmatch(r"[0-9a-f:.]+", gpu["name"]):
            try:
                lines = (Path("/proc/driver/nvidia/gpus") / gpu["name"] / "information").read_text().splitlines()
                gpu["name"] = next((l.partition(":")[2].strip() for l in lines if l.startswith("Model:")), gpu["name"])
            except OSError:
                pass
    return {"cpu": cpu, "os": distro, "kernel": platform.release(),
            "gpus": gpus or [{"vendor": "other", "name": "GPU unavailable"}]}


def _gpu(name):
    value = name.lower().split(" (radeonsi")[0]
    vendor = ("nvidia" if re.search(r"nvidia|geforce|\b[gr]tx", value) else
              "intel" if "intel" in value else
              "amd" if re.search(r"radeon|\bamd\b|\bati\b", value) else "other")
    value = re.sub(r"\((?:tm|r)\)", "", value)
    model = re.search(r"\b(rtx|gtx|rx|arc\s*[ab]|uhd(?: graphics)?|vega|radeon(?=\s*\d{3}m\b))\s*[- ]?(\d{1,4})"
                      r"\s*(xtx|xt|ti super|ti|super|gre|m)?\b", value)
    if not model:
        return vendor, "", ""
    kind, num, suffix = model.groups()
    kind = kind.split(" graphics")[0].replace(" ", "")
    mobile = " mobile" if re.search(r"laptop|mobile|max-q", value) else ""
    return vendor, kind + num + (suffix or "") + mobile, kind + num[:-2] if len(num) == 4 else ""


def _cpu_family(name):
    name = re.sub(r"\((?:tm|r)\)", "", name.lower())
    match = re.search(r"\b(ryzen\s*[3579]|core\s*(?:ultra\s*|i)[3579]|xeon|threadripper)\b",
                      name)
    return match[1].replace(" ", "") if match else ""


def similarity(row, gpu, cpu):
    if row["device"].lower() not in ("", "pc", "desktop", "laptop"):
        return 0
    _, model, series = _gpu(gpu["name"])
    vendor, other, family = _gpu(row["gpu"])
    if vendor == "other" or vendor != gpu["vendor"]:
        return 0
    same_cpu = bool(_cpu_family(cpu) and _cpu_family(cpu) == _cpu_family(row["cpu"]))
    if model and model == other:
        return 4 + int(same_cpu)
    if series and series == family:
        return 3
    return 1 + int(same_cpu)


def recommend(rows, gpu, cpu):
    """Prefer close matches, broadening only when fewer than two outcomes exist."""
    ranked = sorted([(similarity(r, gpu, cpu), r) for r in rows], key=lambda x: -x[0])
    level = 0
    for cutoff in range(len(LEVELS) - 1, 0, -1):
        if sum(score >= cutoff and r["result"] != "Unknown" for score, r in ranked) >= 2:
            level = cutoff
            break
    peers = [r for score, r in ranked if level and score >= level and r["result"] != "Unknown"]
    passed = [r for r in peers if r["result"] != "Failed"]
    problems = [r for r in passed if r["result"] == "Works with issues"]
    wins = Counter(r["layer"] for r in passed if protondb._parse_report_version(r["layer"]) not in ("", "native"))
    failed = Counter(r["layer"] for r in peers if r["result"] == "Failed")
    layer_issues = Counter(r["layer"] for r in problems)

    def preference(key):
        # A popular workaround with recurring problems should not displace
        # a runner that has several independent, trouble-free results.
        clean = wins[key] - layer_issues[key]
        return clean >= 2 and clean > failed[key], wins[key], -failed[key], clean

    choices = [k for k, n in wins.items() if n >= 2 and n > failed[k]]
    choices.sort(key=preference, reverse=True)
    layer = choices[0] if choices else ""
    if len(choices) > 1 and preference(layer) == preference(choices[1]):
        layer = ""
    options = Counter(k for r in passed if r["layer"] != "native" for k in r["options"] if k in LABELS)
    losses = Counter(k for r in peers if r["result"] == "Failed" for k in r["options"])
    suggestions = {k: n for k, n in options.most_common() if n >= 2 and n > losses[k]}
    return dict(ranked=ranked, level=level, total=len(peers), passed=len(passed), layer=layer,
                issues=len(problems), layer_issues=layer_issues,
                option_issues=Counter(k for r in problems if r["layer"] != "native" for k in r["options"]),
                wins=wins, failed=failed, options=suggestions, losses=losses)


def exclusions():
    blocked = lo.hardware_limits()
    if not lo.gamemode_installed():
        blocked["gamemode"] = "GameMode is unavailable."
    if not lo.mangohud_installed():
        blocked["mangohud"] = "MangoHud is unavailable."
    if not os.environ.get("WAYLAND_DISPLAY"):
        blocked["wayland"] = "No Wayland display was detected."
    return blocked


def match_description(level):
    if not level:
        return "Too few similar systems"
    if level <= 2:
        return f"Broad match · {LEVELS[level]} (GPU models may differ)"
    return LEVELS[level]


def stage(options, keys, is_proton):
    """Merge only fixed choices, leaving explicit overrides and unrelated edits intact."""
    result = dict(options)
    env, args = lo.parse_advanced(options)
    blocked = exclusions()
    proton_keys = {s.key for s in lo.PROTON_SWITCHES} | set(ENV) | {"large_address_aware", "use_wined3d"}
    for key in keys:
        if key not in LABELS or key in blocked or (key in proton_keys and not is_proton):
            raise ValueError(f"{LABELS.get(key, key)} is unavailable with the current hardware or runner.")
        if key in ENV:
            token = ENV[key]
            name, value = token.split("=", 1)
            if name in env and env[name] != value:
                raise ValueError(f"Your advanced settings already define {name}.")
            if name not in env:
                result["env_vars"] = (result.get("env_vars", "") + " " + token).strip()
        elif key in ARGS:
            if ARGS[key] not in args:
                result["launch_args"] = (result.get("launch_args", "") + " " + ARGS[key]).strip()
        else:
            variables = [token.partition("=")[0] for token, choice in ASSIGNMENTS.items() if key == choice]
            if key == "disable_sync":
                variables.extend(("PROTON_NO_ESYNC", "PROTON_NO_FSYNC", "WINEESYNC", "WINEFSYNC"))
            for variable in variables:
                if variable in env:
                    raise ValueError(f"Check your advanced setting for {variable} first.")
            if key == "mangohud" and options.get("dxvk_hud"):
                raise ValueError("Turn off DXVK HUD before adding MangoHud.")
            result[key] = True
    if result.get("disable_dxr") and "VKD3D_CONFIG" in lo.parse_advanced(result)[0]:
        raise ValueError("Choose one VKD3D_CONFIG override at a time.")
    return result


def shared_rows(rows):
    if not isinstance(rows, list) or len(rows) > 40:
        return None
    cleaned = []
    for row in rows:
        if (not isinstance(row, dict) or row.get("result") not in (*RESULTS, "Unknown")
                or not isinstance(row.get("issues"), list) or not isinstance(row.get("options"), list)):
            return None
        item = {k: _text(row.get(k)) for k in ("device", "gpu", "cpu", "gpuDriver", "kernel", "os",
                                               "ram", "date", "layer", "result")}
        item["options"] = [k for k in row["options"] if isinstance(k, str) and k in LABELS]
        item["issues"] = [_text(v, 40) for v in row["issues"][:8]]
        cleaned.append(item)
    return cleaned


def cached(game_id):
    from storage import network_cache
    if network_cache.configured():
        with db.get_connection() as conn:
            game = conn.execute("SELECT steam_app_id FROM metadata WHERE game_id=?", (game_id,)).fetchone()
        if game and game[0]:
            try:
                record = network_cache.read("protondb", int(game[0]))
                report = record.data and protondb._validated_report(record.data)
                if report:
                    when = datetime.fromtimestamp(record.stamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    return report["sample_rows"], when
            except (OSError, ValueError, OverflowError):
                return [], ""

    with db.get_connection() as conn:
        row = conn.execute("""SELECT reports, fetched_at FROM compatibility_samples
                              WHERE game_id=?""", (game_id,)).fetchone()
    if row:
        return json.loads(row["reports"]), row["fetched_at"]
    return [], ""


def record_test(game, gpu, system, result, notes):
    if result not in RESULTS:
        raise ValueError("Choose a test result.")
    options = lo.get_effective_options(game["id"])
    active = [LABELS[k] for k in LABELS if options.get(k) is True]
    env, args = lo.parse_advanced(options)
    active += [v for v in ENV.values() if v.partition("=")[2] == env.get(v.partition("=")[0])]
    active += [arg for arg in ARGS.values() if arg in args]
    if options.get("limit_fps"):
        active.append(f"{options['fps_limit']} FPS")
    system_text = " · ".join(filter(None, [gpu["name"], system["cpu"], system["os"], system["kernel"]]))
    with db.get_connection() as conn:
        conn.execute("""INSERT INTO compatibility_tests(game_id,result,runner,hardware,options,notes)
                        VALUES (?,?,?,?,?,?)""", (game["id"], result, game["proton_version"] or "",
                        system_text, ", ".join(active), notes.strip()))


def local_tests(game_id):
    with db.get_connection() as conn:
        return conn.execute("SELECT * FROM compatibility_tests WHERE game_id=? ORDER BY id DESC",
                            (game_id,)).fetchall()
