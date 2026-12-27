"""What to do with each file of a finished project, and what each option would give.

One project choice with exceptions per group and per file. The preview, the job and the
Web UI read the same facts from here. Nothing in this module writes, encodes or deletes a file.
"""

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .acceptance import preservation_gaps
from .advisories import editor_advisories
from .archive import MINIMUM_SAVING
from .core import inspect_source
from .encoders import SPECS
from .formats import RESOLUTIONS, output_video, retention
from .jobs import footage_facts, keep_reason, refuse_changed
from .mux import stream_gaps
from .planning import file_estimates
from .presets import inspect_preset, make_preset, resolve_settings, with_policies

KEEP, SMALLER, FEWER_PIXELS = "keep", "smaller", "fewer-pixels"
OPTIONS = {
    KEEP: "Keep unchanged",
    SMALLER: "Smaller file, same size in pixels",
    FEWER_PIXELS: "Smaller file, fewer pixels",
}
# The archive runner encodes video only; every other group always stays unchanged.
SELECTABLE = ("camera_clips", "finished_exports", "unknown")
USES = ("watch", "edit", "store", "unknown")


def make_choices(
    project: str | None = None,
    groups: list[str] | None = None,
    files: list[str] | None = None,
    *,
    use: str | None = None,
    device: str | None = None,
    playback: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """The choices document a job saves, from `NAME=OPTION` exceptions."""

    def exceptions(items: list[str] | None, kind: str) -> dict[str, str]:
        found: dict[str, str] = {}
        for item in items or []:
            # File names may hold "="; option names never do.
            name, separator, option = item.rpartition("=")
            if not separator:
                raise ValueError(f"{kind} choice {item!r} must be NAME=OPTION")
            name = Path(name).as_posix() if kind == "File" else name
            if found.setdefault(name, option) != option:
                raise ValueError(f"{kind} choices disagree about {name}")
        return found

    choices = {
        "project": project or KEEP,
        "groups": exceptions(groups, "Group"),
        "files": exceptions(files, "File"),
        "use": use or "unknown",
        "device": device,
        "playback": playback or [],
    }
    validate_choices(choices)
    return choices


def validate_choices(choices: Any) -> None:
    if not isinstance(choices, dict) or set(choices) != {
        *("project", "groups", "files", "use", "device", "playback")
    }:
        raise ValueError("Choices need project, groups, files, use, device and playback")
    if not isinstance(choices["groups"], dict) or not isinstance(choices["files"], dict):
        raise ValueError("Group and file choices must be objects")
    for option in (choices["project"], *choices["groups"].values(), *choices["files"].values()):
        if option not in OPTIONS:
            raise ValueError(f"Unknown choice {option!r}; use {', '.join(OPTIONS)}")
    if unknown := set(choices["groups"]) - set(SELECTABLE):
        raise ValueError(
            f"No choice for group {sorted(unknown)[0]!r}; only {', '.join(SELECTABLE)} can change"
        )
    if choices["use"] not in USES:
        raise ValueError(f"Intended use must be one of {', '.join(USES)}")
    if choices["device"] is not None and not isinstance(choices["device"], str):
        raise ValueError("The playback device must be text")
    if not isinstance(choices["playback"], list) or any(
        not isinstance(item, dict)
        or set(item) != {"format", "result", "evidence"}
        or not all(isinstance(text, str) and text for text in item.values())
        or item["result"] not in ("plays", "fails")
        for item in choices["playback"]
    ):
        raise ValueError("Playback results need a format, plays or fails, and evidence")
    if choices["playback"] and not choices["device"]:
        raise ValueError("A playback result needs the device it was seen on")


def require_presets(choices: dict[str, Any], presets: dict[str, dict[str, Any]]) -> None:
    used = {choices["project"], *choices["groups"].values(), *choices["files"].values()}
    if missing := used - {KEEP} - presets.keys():
        flag = "--preset" if SMALLER in missing else "--fewer-pixels"
        raise ValueError(f"Add {flag} for the files that become smaller")


def other_sizes(form: str, results: dict[str, str]) -> str | None:
    """What the user saw for this format at other sizes; it proves nothing about this one."""
    base, _, _ = form.rpartition("/")
    seen = [
        f"{result} at {name.rpartition('/')[2]}"
        for name, result in sorted(results.items())
        if name.rpartition("/")[0] == base
    ]
    if form in results or not seen:
        return None
    return f"same format {', '.join(seen)}; this size not checked"


def decide(choices: dict[str, Any], path: str, group: str) -> tuple[str, str]:
    """The option for one file, and which rule chose it: file, group, project or default."""
    if path in choices["files"]:
        return choices["files"][path], "file"
    if group in choices["groups"]:
        return choices["groups"][group], "group"
    if group in ("camera_clips", "finished_exports"):
        return choices["project"], "project"
    return KEEP, "default"


def option_presets(
    smaller: dict[str, Any] | None,
    fewer_pixels: dict[str, Any] | str | None,
    policies: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """One preset per option. `fewer_pixels` is a preset, or a resolution to give `smaller`.

    A resolution given to a preset is a new, unmeasured setting, so its sizes stay unknown.
    """
    presets = {}
    if smaller is not None:
        document = _document(smaller)
        if document["settings"].get("resolution", "original") != "original":
            raise ValueError("--preset reduces the picture size; pass it with --fewer-pixels")
        presets[SMALLER] = with_policies(document, policies or {})
    if isinstance(fewer_pixels, str):
        if not RESOLUTIONS.get(fewer_pixels):
            sizes = ", ".join(name for name, size in RESOLUTIONS.items() if size)
            raise ValueError(f"--fewer-pixels takes a preset file or one of {sizes}")
        if SMALLER not in presets:
            raise ValueError("--fewer-pixels with a size also needs --preset")
        settings = {**presets[SMALLER]["settings"], "resolution": fewer_pixels}
        settings.pop("benchmark_identity", None)
        settings["evidence_status"] = "unmeasured-resolution"
        presets[FEWER_PIXELS] = make_preset(
            settings,
            f"{presets[SMALLER]['name']}, at most {fewer_pixels}",
            "The same encoder settings with fewer pixels. Size, time and quality were not measured.",
        )
    elif fewer_pixels is not None:
        document = _document(fewer_pixels)
        if document["settings"].get("resolution", "original") == "original":
            raise ValueError(
                "The --fewer-pixels preset keeps the picture size; pass it as --preset"
            )
        presets[FEWER_PIXELS] = with_policies(document, policies or {})
    return presets


def _document(value: dict[str, Any]) -> dict[str, Any]:
    settings = resolve_settings(value)
    return value if value.get("type") == "archive-preset" else make_preset(settings)


def effects(
    path: Path,
    size: int,
    info: dict[str, Any],
    presets: dict[str, dict[str, Any]],
    failed: dict[str, str],
    ffprobe: str,
    recall: Callable[..., Any] = lambda _kind, read: read(),
) -> dict[str, dict[str, Any]]:
    """What each option would do to one readable video, or why it would stay unchanged.

    These are the job check's own rules without its one-frame encode, so `job inspect` can
    still keep more files. `failed` maps an output format to the user's failed playback.
    """
    if not presets:
        return {}
    try:
        seconds = min(1, float(info["format"]["duration"]))
        video = recall("inspect", lambda: inspect_source(path, 0, seconds, ffprobe))
    except (ValueError, KeyError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        reason = str(error) if isinstance(error, ValueError) else "ffprobe could not check it"
        return {option: {"kept_because": reason} for option in presets}

    found = {}
    for option, preset in presets.items():
        settings = preset["settings"]
        try:
            target = output_video(video, settings)
            gaps = preservation_gaps(path, info, settings) + stream_gaps(info, settings)
        except ValueError as error:
            found[option] = {"kept_because": str(error)}
            continue
        form = "/".join(
            (
                *(SPECS[settings["encoder"]][0], target["pix_fmt"]),
                *(settings.get("container", "mkv"), f"{target['width']}x{target['height']}"),
            )
        )
        estimate = file_estimates(info, settings, preset["evidence"].get("estimates", {}), size)
        minimum = settings.get("minimum_saving", MINIMUM_SAVING)
        if form in failed:
            gaps.append(failed[form])
        if estimate.get("likely_small_saving"):
            gaps.append(f"Expected to save less than the {minimum:.0%} minimum")
        scope = inspect_preset(preset, {"footage": [footage_facts(video)]})["footage_scope"]
        found[option] = {
            "kept_because": gaps[0] if gaps else None,
            "format": form,
            "output_bytes": estimate.get("output_bytes"),
            "fewer_pixels": (target["width"], target["height"])
            != (video["width"], video["height"]),
            "measured_footage": scope == "matches historical scope",
        }
    return found


def grouped_reasons(rows: list[tuple[int, str]]) -> list[dict[str, Any]]:
    """(bytes, reason) pairs by stable reason code, with the job flag that would change it."""
    groups: dict[str, dict[str, Any]] = {}
    for size, reason in rows:
        found = keep_reason(reason)
        group = groups.setdefault(
            found["reason"], {**found, "files": 0, "bytes": 0, "example": reason}
        )
        group["files"] += 1
        group["bytes"] += size
    return sorted(groups.values(), key=lambda group: -group["files"])


def kept_facts(settings: dict[str, Any]) -> dict[str, str]:
    """What a copy keeps, from the retention rules that the encode applies and then checks."""
    policy = retention(settings)
    audio = {
        "copy": "Audio tracks are copied unchanged",
        "aac": f"Audio is converted to AAC, {policy['audio_kbps_per_channel']} kbps per channel",
        "none": "All audio is removed",
    }[policy["audio_mode"]]
    if policy["drop_audio_tracks"] and policy["audio_mode"] != "none":
        removed = ", ".join(str(track) for track in policy["drop_audio_tracks"])
        audio += f"; removed track numbers: {removed}"
    pixel = settings["pixel_format"]
    return {
        "audio": audio,
        "captions": (
            "Caption tracks inside a video are copied"
            if policy["subtitles"] == "copy"
            else "Caption tracks inside a video are removed"
        )
        + "; separate caption files stay where they are",
        "color": (
            "Bit depth and chroma stay the same" if pixel == "source" else f"Converted to {pixel}"
        )
        + "; color tags are checked against the original",
        "orientation": "Rotation and crop are kept; a clip that would lose them stays unchanged",
        "timing": "Frame rate and frame count are checked; variable-frame-rate clips stay unchanged",
        "timecode": {
            "preserve": "Timecode is kept",
            "drop": "Timecode is removed",
            "reject": "Clips with timecode stay unchanged",
        }[settings.get("timecode_mode", "reject")],
        "camera_data": {
            "preserve": "Camera data tracks are copied",
            "drop": "Camera data tracks and cover art are removed",
            "reject": "Clips with camera data tracks or cover art stay unchanged",
        }[settings.get("data_mode", "reject")],
        "metadata": "File details such as the camera name are "
        + (
            "removed"
            if policy["metadata"] != "copy"
            # `archive.verify_archive` skips this check for version 1.
            else "copied, but settings of version 1 do not check them"
            if settings["version"] == 1
            else "copied and checked"
        ),
    }


def lost_facts(settings: dict[str, Any]) -> list[str]:
    """The `kept_facts` that this preset removes or converts."""
    policy = retention(settings)
    lost = {
        "audio": policy["audio_mode"] != "copy" or bool(policy["drop_audio_tracks"]),
        "captions": policy["subtitles"] != "copy",
        "color": settings["pixel_format"] != "source",
        "timecode": settings.get("timecode_mode") == "drop",
        "camera_data": settings.get("data_mode") == "drop",
        "metadata": policy["metadata"] != "copy",
    }
    return [name for name, is_lost in lost.items() if is_lost]


def options_report(
    rows: list[dict[str, Any]],
    found: dict[str, dict[str, dict[str, Any]]],
    presets: dict[str, dict[str, Any]],
    choices: dict[str, Any],
) -> dict[str, Any]:
    """Each option on its own, as if it were chosen for every readable video of a group."""
    reported = {item["format"]: item for item in choices["playback"]}
    report = {}
    for option, preset in presets.items():
        settings = preset["settings"]
        groups, formats = {}, {}
        kept_everywhere, copied_anywhere = [], False
        for group in SELECTABLE:
            videos = [
                (row, found[row["path"]][option])
                for row in rows
                if row["group"] == group and option in found.get(row["path"], {})
            ]
            copied = [(row, effect) for row, effect in videos if not effect["kept_because"]]
            kept = [
                (row["bytes"], effect["kept_because"])
                for row, effect in videos
                if effect["kept_because"]
            ]
            source = sum(row["bytes"] for row, _ in copied)
            sizes = [effect["output_bytes"] for _, effect in copied]
            output = None if None in sizes else sum(sizes)
            groups[group] = {
                "files": len(copied),
                "source_bytes": source,
                "output_bytes": output,
                "potential_savings_bytes": None if output is None else source - output,
                "fewer_pixels_files": sum(effect["fewer_pixels"] for _, effect in copied),
                "unmeasured_footage_files": sum(
                    not effect["measured_footage"] for _, effect in copied
                ),
                "stay_unchanged": grouped_reasons(kept),
            }
            kept_everywhere += kept
            copied_anywhere |= bool(copied)
            for _, effect in videos:
                if "format" in effect:
                    formats[effect["format"]] = formats.get(effect["format"], 0) + 1
        excluded = grouped_reasons(kept_everywhere)
        report[option] = {
            "label": OPTIONS[option],
            "preset": preset["name"],
            "resolution": settings.get("resolution", "original"),
            # Set only when the option can change no file at all.
            "excluded_because": excluded[0]["example"]
            if excluded and not copied_anywhere
            else None,
            "groups": groups,
            "keeps": kept_facts(settings),
            "loses": lost_facts(settings),
            "playback": [
                {
                    "device": choices["device"],
                    "format": form,
                    "files": formats[form],
                    "result": reported.get(form, {}).get("result", "unknown"),
                    "evidence": reported.get(form, {}).get("evidence"),
                    "other_sizes": other_sizes(
                        form, {name: item["result"] for name, item in reported.items()}
                    ),
                    "short_check": None
                    if form in reported
                    else _short_check(form, rows, choices["device"]),
                }
                for form in sorted(formats)
            ],
            "editor_notes": [
                {key: note[key] for key in ("title", "message", "action")}
                for note in editor_advisories(
                    [{"pix_fmt": form.split("/")[1]} for form in sorted(formats)],
                    encoders=[settings["encoder"]],
                    container=settings.get("container", "mkv"),
                )
            ]
            if formats and choices["use"] in ("edit", "unknown")
            else [],
            "basis": "Sizes come only from this preset's own measurements; otherwise they are "
            "unknown. The job check can still keep more files unchanged.",
        }
    return report


def _short_check(form: str, rows: list[dict[str, Any]], device: str | None) -> dict[str, Any]:
    """A playback test the user does on their own device; ArchiveBench only records the answer."""
    same = next((row["path"] for row in rows if row.get("format") == form), None)
    return {
        "play": same,
        "how": (
            f"Play {same} on {device or 'the device'}; it already has this format."
            if same
            else f"Archive one short clip first and play that copy on {device or 'the device'}."
        )
        + " Watch and listen for 30 seconds and jump to another point.",
        "record": f"--playback-check {form}=plays (or =fails)",
    }


def job_parts(
    report: dict[str, Any], presets: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """The main preset, files and exceptions that turn a preview's choices into one job."""
    chosen = {row["path"]: row["choice"] for row in report["files"] if row["in_copy"]}
    if not chosen:
        why = "; ".join(
            f"{group['files']} files: {group['example']}" for group in report["chosen_but_kept"]
        )
        raise ValueError(
            "These choices leave every file unchanged, so there is no job to create"
            + (f" ({why})" if why else "")
        )
    if changed := [item["path"] for item in report["problems"] if item["path"] in chosen]:
        refuse_changed(changed, "the preview")
    used = [option for option in presets if option in chosen.values()]
    project = report["choices"]["project"]
    main = project if project in used else used[0]
    return (
        presets[main],
        sorted(chosen),
        [
            {"path": path, "action": "other-resolution", "preset": presets[option]}
            for path, option in sorted(chosen.items())
            if option != main
        ],
    )
