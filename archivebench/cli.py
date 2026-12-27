"""The same CLI is used by people, Codex and Claude."""

import argparse
import contextlib
import difflib
import errno
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .archive import DetailedError, archive, candidates, cleanup, read_manifest
from .core import benchmark, primary, probe, run, save, validate_config
from .encoders import discover
from .hardware import DEFAULT_ENCODERS, availability, inventory, suggested_encoders
from .report import comparison_summary, write_report
from .formats import RESOLUTIONS, VARIANT_PRESETS, format_variants, output_video
from .locks import lock_owner, recoverable
from .sampling import fresh_sections
from .validation import quality_targets
from .presets import inspect_preset, make_preset, resolve_settings, starter_paths
from .programs import identified
from .experiments import experiment_plan
from .jobs import create_job, discover_job, plan_report, resume_destination, run_job
from .selection import chosen_job, selected_job
from .choices import OPTIONS, USES, option_presets
from .contents import contents_text, preview_contents, shorten
from .copies import copies_text, find_copies, job_copies, job_copies_lines
from .review import inspect_review, launch_review, prepare_review, record_review, saved_reviews
from .acceptance import inspect_acceptance, record_acceptance
from . import clients, health, problems
from . import overview as archive_overview
from . import recovery as archive_recovery
from .hardware_limits import check_capability, LAYOUTS
from . import optimization, worth
from .calibration import PURPOSES


def wizard(config_path: Path, comparison: str = "initial", strategy: str = "tune") -> None:
    root = Path(input("Source clip or folder: ").strip().strip('"')).resolve()
    files = candidates(root) if root.is_dir() else [root]
    if not files:
        raise ValueError("No eligible clips found")
    for i, path in enumerate(files):
        print(f"{i + 1}: {path.name}")
    selection = input("Choose clip numbers (comma-separated, e.g. 1,3,5): ")
    picked = [files[int(number.strip()) - 1] for number in selection.split(",")]
    if strategy == "tune" and comparison == "initial" and len(picked) > 2:
        raise ValueError(
            "Initial comparison accepts at most two clips; use setup --comparison comprehensive for wider coverage"
        )
    profile = input("Profile compact/editing [compact]: ").strip() or "compact"
    mode = (
        (input("Mode quick/thorough [quick]: ").strip() or "quick")
        if strategy == "tune"
        else "quick"
    )
    encoder_choice = input("Encoders, comma-separated [auto: verified choices; or all]: ").strip()
    encoders = [
        value.strip() for value in (encoder_choice or "libx265,libsvtav1,hevc_nvenc").split(",")
    ]
    if encoders == ["all"]:
        if strategy == "fixed":
            encoders, _ = discover(run(["ffmpeg", "-encoders"]))
        elif comparison != "comprehensive":
            raise ValueError("All encoders requires setup --comparison comprehensive")
        else:
            encoders = []
    encode_repeats = int(
        input(
            "Measured encodes per setting [1; use 2, 3 or more only to repeat timing measurements]: "
        ).strip()
        or "1"
    )
    targets = (
        quality_targets(
            {
                "target_vmafs": [
                    float(value.strip())
                    for value in (
                        input(
                            "VMAF targets, comma-separated [80,90,95,97; or one target]: "
                        ).strip()
                        or "80,90,95,97"
                    ).split(",")
                ]
            }
        )
        if strategy == "tune"
        else [95]
    )
    for index, variant in enumerate(VARIANT_PRESETS, 1):
        print(f"{index}: {variant['label']} ({variant['pixel_format']}, {variant['resolution']})")
    choice = (
        input(
            "Choose format preset numbers, comma-separated [1]; or source/yuv420p/yuv420p10le/yuv422p/yuv422p10le for a custom variant: "
        ).strip()
        or "1"
    )
    if choice in ("source", "yuv420p", "yuv420p10le", "yuv422p", "yuv422p10le"):
        pixel = choice
        resolution = (
            input("Resolution original/2160p/1440p/1080p/720p [original, never upscale]: ").strip()
            or "original"
        )
        variants = [
            {"id": "custom", "label": "Custom", "pixel_format": pixel, "resolution": resolution}
        ]
    else:
        numbers = [int(number.strip()) for number in choice.split(",")]
        if any(number < 1 or number > len(VARIANT_PRESETS) for number in numbers):
            raise ValueError("Choose a listed format preset number")
        variants = [dict(VARIANT_PRESETS[number - 1]) for number in numbers]
        pixel, resolution = variants[0]["pixel_format"], variants[0]["resolution"]
    print(
        "Each named combination is tested separately. Edit its label and video policy in the saved config. Expanding bit depth/chroma cannot restore absent detail."
    )
    print(
        "The benchmark measures video only. These retention choices are saved for archive export."
    )
    audio_mode = input("Audio copy/aac/none [copy, keep original audio]: ").strip() or "copy"
    drop = input("Audio track numbers to omit, comma-separated [none; keep every track]: ").strip()
    drop_tracks = [int(number.strip()) for number in drop.split(",")] if drop else []
    audio_rate = int(input("AAC kbps per channel [192]: ") or "192") if audio_mode == "aac" else 192
    subtitles = input("Subtitles copy/drop [copy]: ").strip() or "copy"
    attachments = input("Attachments copy/drop [copy]: ").strip() or "copy"
    metadata = input("Metadata and chapters copy/drop [copy]: ").strip() or "copy"
    budget = float(input("Total time budget in minutes [30]: ") or "30")
    samples = []
    for path in picked:
        duration = float(probe(path)["format"]["duration"])
        start = float(input(f"{path.name}: sample start in seconds [0]: ") or "0")
        seconds = min(
            5 if strategy == "fixed" else 6 if mode == "quick" else 20, max(0, duration - start)
        )
        print(
            f"Sample: {start:.1f}s to {start + seconds:.1f}s; choose different scenes for motion, detail and noise."
        )
        samples.append({"path": str(path), "label": path.name, "start": start, "seconds": seconds})
    config = {
        "version": 1,
        "profile": profile,
        "mode": mode,
        "comparison": comparison,
        "encode_repeats": encode_repeats,
        "pixel_format": pixel,
        "resolution": resolution,
        "variants": variants,
        "audio_mode": audio_mode,
        "drop_audio_tracks": drop_tracks,
        "audio_kbps_per_channel": audio_rate,
        "subtitles": subtitles,
        "attachments": attachments,
        "metadata": metadata,
        "target_vmaf": max(targets),
        "target_vmafs": targets,
        "tolerance": 0.5,
        "budget_minutes": budget,
        "samples": samples,
        "encoders": encoders,
    }
    print(
        "Checking hardware and exact output formats: up to 3 synthetic frames per setting, 10 seconds per probe, 30 seconds total. No footage is encoded."
    )
    check = {**config, "strategy": strategy}
    if not encoder_choice:
        check["encoders"] = list(DEFAULT_ENCODERS)
    capabilities = availability(check)
    print(json.dumps(capabilities, indent=2))
    if not encoder_choice:
        config["encoders"] = suggested_encoders(capabilities)
        if not config["encoders"]:
            raise ValueError(
                "No verified defaults. Review doctor --config output or rerun setup with explicit encoders; no format was changed."
            )
    if strategy == "fixed":
        from .experiments import fixed_settings

        config["strategy"] = "fixed"
        config["fixed_settings"] = fixed_settings(config)
        config.pop("target_vmafs")
        config.pop("target_vmaf")
        validate_config(config)
        if config_path.exists():
            raise ValueError("Config already exists; choose a new path")
        save(config_path, config)
        print(json.dumps(experiment_plan(config), indent=2))
        print(
            f"Saved {config_path}. Fixed settings, no VMAF search. Review the settings and run archivebench benchmark CONFIG --output RUN. Presets are measured starting points; visual review remains separate."
        )
        return
    if config_path.exists():
        raise ValueError("Config already exists; choose a new path")
    validate_config(config)
    durations = {str(path): float(probe(path)["format"]["duration"]) for path in picked}
    proposals = fresh_sections(samples, durations)
    unavailable = [section for section in proposals if "unavailable" in section]
    if unavailable:
        config["validation_unavailable"] = [section["unavailable"] for section in unavailable]
        print(
            "Fresh-footage validation unavailable for at least one source. Results remain provisional. Choose shorter tuning sections or longer sources in the saved config."
        )
    else:
        config["validation_samples"] = proposals
        config["validation_reserve"] = 0.3
        for section in proposals:
            print(
                f"Fresh section: {Path(section['path']).name}, {section['start']:.1f}s to {section['start'] + section['seconds']:.1f}s. Review or replace validation_samples in the saved config before running."
            )
        print("One total budget: 70% tuning, 30% reserved for fixed-setting validation.")
    for variant in variants:
        for path in picked:
            video = primary(probe(path))
            try:
                target = output_video(video, variant)
                print(
                    f"{variant['label']} / {path.name}: {video['width']}x{video['height']} {video['pix_fmt']} -> {target['width']}x{target['height']} {target['pix_fmt']}"
                )
            except ValueError as error:
                print(f"{variant['label']} / {path.name}: unsupported: {error}")
    print(
        f"Measured encodes per setting: {encode_repeats} for tuning and validation. Repeats improve timing confidence, not picture quality. Screening and pilots are separate."
    )
    print(
        f"Compression tuning searches VMAF {targets} using shared measurements. More targets add distinct settings, not timing repeats. VMAF is a model score, not a percentage of original quality."
    )
    print(
        f"Experiment upper bound and saved choices: {json.dumps(experiment_plan(config))}. Review footage, controls and bounds before execution."
    )
    save(config_path, config)
    print(
        f"Saved {config_path}. Review it, then run: archivebench benchmark {config_path} --output runs/my-test"
    )


JOB_EXAMPLES = """examples:
  archivebench job create D:/Jobs/project.json --source "D:/Projects/Project" \\
      --output "E:/Archived Footage/Project" --preset preset.json \\
      --container mov --timecode preserve --data preserve --audio copy
  archivebench --json job inspect D:/Jobs/project.json
  archivebench --json job inspect D:/Jobs/project.json --files
  archivebench job run D:/Jobs/project.json --execute
"""


# One runnable example leads each command's --help.
EXAMPLES = {
    "setup": "archivebench setup --config local-config.json",
    "doctor": "archivebench doctor",
    "scan": "archivebench --json scan D:/Footage",
    "explain": "archivebench explain job D:/Jobs/project.json",
    "contents": "archivebench contents D:/Projects/Finished --copy-gb 150 --destination E:/Archive",
    "copies": "archivebench copies D:/Projects/Finished --records E:/Archive",
    "selections": "archivebench selections D:/Projects/Finished --edit D:/Edits/film.otio",
    "reframe": "archivebench --json reframe D:/Footage --delivery 1080x1920 --compare 1080p",
    "benchmark": "archivebench benchmark local-config.json --output runs/my-test",
    "plan": "archivebench plan local-config.json",
    "status": "archivebench status runs/my-test",
    "report": "archivebench report runs/my-test/results.json",
    "archive": "archivebench archive --source D:/Project --output E:/Archive --settings settings.json",
    "cleanup": "archivebench cleanup --output E:/Archive",
    "preset": "archivebench preset list",
    "job": "archivebench --json job inspect D:/Jobs/project.json",
    "review": "archivebench review inspect --results runs/my-test/results.json",
    "recovery": "archivebench --json recovery history D:/Recovery",
    "acceptance": "archivebench acceptance inspect --output E:/Archive",
    "problem": "archivebench --json problem list --output E:/Archive",
    "overview": "archivebench overview E:/Archive F:/Backup --redact",
    "matrix": "archivebench --json matrix D:/Footage/clip.mov",
    "scenes": "archivebench --json scenes D:/Footage/clip.mov --count 3",
    "bench": "archivebench --json bench D:/Footage/clip.mov --output runs/scout --depth scout",
    "optimize": "archivebench --json optimize runs/scout --priority time",
    "timing": "archivebench --json timing runs/scout",
    "pack": "archivebench --json pack runs/scout/results.json --save D:/ArchivePresets",
    "calibrate": "archivebench --json calibrate apply runs/scout/results.json --floor 90",
    "workspace": "archivebench --json workspace init D:/ArchiveWorkspace",
    "ownership": "archivebench --json ownership ownership.json",
    "offload": "archivebench --json offload offload.json",
    "evidence": 'archivebench --json evidence import runs/scout --scope "Client A"',
    "client": "archivebench --json client check project-job.json --rules client-a.json",
    "suggest": 'archivebench --json suggest clip.mov --scope "Client A" --goal smallest',
    "replay": 'archivebench --json replay --scope "Client A" --goal smallest',
    "defects": "archivebench --json defects clip.mov encode.mkv --start 12 --seconds 10",
    "look": "archivebench --json look clip.mov encode.mkv --lut my.cube --lut-kind look",
    "ui": "archivebench ui --run runs/scout",
}


class BadArgument(DetailedError):
    """An argument outside its known values; carries them so the caller need not parse the message."""

    def __init__(self, field: str, value: str, valid: list[str]) -> None:
        close = difflib.get_close_matches(value, valid, 1)
        hint = f" Did you mean {close[0]}?" if close else ""
        super().__init__(
            f"Unknown {field}: {value}.{hint} Valid: {', '.join(valid)}",
            cause="unknown_value",
            field=field,
            value=value,
            valid=valid,
            closest=close[0] if close else None,
        )


def add_policy_arguments(parser: argparse.ArgumentParser, prefix: str = "") -> None:
    """What a copy keeps; the same options for the folder preview and the job."""
    parser.add_argument(
        "--container", choices=("mov", "mp4", "mkv"), help=prefix + "archive container"
    )
    parser.add_argument(
        "--timecode",
        choices=("preserve", "reject", "drop"),
        help=prefix + "camera timecode: preserve (MOV/MP4, verified), reject keeps timecoded "
        "originals, drop removes it",
    )
    parser.add_argument(
        "--data",
        choices=("preserve", "reject", "drop"),
        help=prefix + "camera data such as Sony lens/gyro tracks: preserve (MOV, verified), "
        "reject keeps those originals, drop removes it (and cover art)",
    )
    parser.add_argument(
        "--audio",
        choices=("copy", "aac", "none"),
        help=prefix + "copy audio unchanged, convert to AAC, or remove it",
    )
    parser.add_argument(
        "--drop-audio-track",
        type=int,
        action="append",
        metavar="N",
        help=prefix + "remove audio track N (1-based); repeat for more tracks",
    )


def add_choice_arguments(parser: argparse.ArgumentParser, prefix: str = "") -> None:
    """What happens to each file; the same options for the folder preview and the job."""
    options = ", ".join(OPTIONS)
    parser.add_argument(
        "--prefer",
        choices=tuple(OPTIONS),
        help=prefix + "choice for camera clips and finished exports; unknown files stay unchanged",
    )
    parser.add_argument(
        "--group",
        action="append",
        metavar="GROUP=CHOICE",
        help=prefix + "exception for camera_clips, finished_exports or unknown "
        f"({options}); repeatable",
    )
    parser.add_argument(
        "--pick",
        action="append",
        metavar="FILE=CHOICE",
        help=prefix + "exception for one file, by its path inside the folder; repeatable",
    )
    parser.add_argument(
        "--picks",
        type=Path,
        metavar="SELECTIONS.json",
        help=prefix + "file exceptions from a saved `archivebench --json selections` result",
    )
    parser.add_argument(
        "--fewer-pixels",
        metavar="PRESET|SIZE",
        help=prefix
        + "preset for fewer pixels, or "
        + ", ".join(name for name, size in RESOLUTIONS.items() if size)
        + " to limit --preset to that size",
    )
    parser.add_argument("--use", choices=USES, help=prefix + "what the copies are for")
    parser.add_argument("--device", help=prefix + "device the copies must play on")
    parser.add_argument(
        "--playback-check",
        action="append",
        metavar="FORMAT=RESULT",
        help=prefix + "what you saw on --device: CODEC/PIXEL_FORMAT/CONTAINER/WIDTHxHEIGHT=plays "
        "or =fails, e.g. hevc/yuv420p10le/mov/3840x2160=fails; repeatable",
    )
    parser.add_argument(
        "--playback-evidence",
        help=prefix + "how and when you checked; required with --playback-check",
    )


def add_contents_arguments(parser: argparse.ArgumentParser) -> None:
    """What a folder preview takes; `contents` and `explain contents` must accept the same."""
    parser.add_argument(
        "--copy-gb",
        type=float,
        metavar="GB",
        help="Total size of the smaller copy (1 GB = 1,000,000,000 bytes); unknown when omitted",
    )
    parser.add_argument(
        "--copy-of",
        action="append",
        choices=("camera_clips", "finished_exports"),
        help="Group whose video the copy covers, repeatable (default: camera_clips)",
    )
    parser.add_argument(
        "--destination", type=Path, help="Existing folder on the drive that would hold the copy"
    )
    parser.add_argument(
        "--preset", type=Path, help="Preset for smaller files with the same size in pixels"
    )
    add_choice_arguments(parser)
    add_policy_arguments(parser)


def job_policies(args: argparse.Namespace) -> dict[str, Any]:
    return {
        key: value
        for key, value in (
            ("container", args.container),
            ("timecode_mode", args.timecode),
            ("data_mode", args.data),
            ("audio_mode", args.audio),
            ("drop_audio_tracks", args.drop_audio_track),
        )
        if value is not None
    }


def choice_inputs(args: argparse.Namespace) -> dict[str, Any]:
    """`preview_contents` arguments for the choices, shared by the preview and `job create`."""
    policies = job_policies(args)
    fewer: Any = args.fewer_pixels
    if fewer and fewer not in RESOLUTIONS:
        fewer = json.loads(Path(fewer).read_text(encoding="utf-8"))
    smaller = json.loads(args.preset.read_text(encoding="utf-8")) if args.preset else None
    if policies and smaller is None and not isinstance(fewer, dict):
        raise ValueError("The container, timecode, data and audio options need a preset")
    picks = args.pick
    if args.picks:
        from .selections import load_picks

        picks = [*(picks or []), *load_picks(args.picks, args.source)]
    return {
        "presets": option_presets(smaller, fewer, policies),
        "prefer": args.prefer,
        "group_choices": args.group,
        "file_choices": picks,
        "use": args.use,
        "device": args.device,
        "playback_checks": args.playback_check,
        "playback_evidence": args.playback_evidence,
    }


def shell_join(words: list[str]) -> str:
    """A command to paste into the user's shell: PowerShell on Windows, a POSIX shell elsewhere."""
    if os.name != "nt":
        return shlex.join(words)
    # PowerShell also ends a quoted text at a curly quote, and splits a bare -option at a dot.
    return " ".join(
        word
        if re.fullmatch(r"-[\w=-]+|[\w/:.][\w/:.=-]*", word, re.ASCII)
        else "'" + re.sub("(['\u2018-\u201b])", r"\1\1", word) + "'"
        for word in words
    )


def job_command(args: argparse.Namespace, selection_id: str) -> str:
    """The `job create` command that saves the choices of a `contents` preview."""
    command = ["archivebench", "job", "create", "JOB.json", "--output", "ARCHIVE"]
    # One word per option, because a file name may start with a dash.
    command += [f"--source={args.source}"]
    names = (
        "preset",
        "prefer",
        "group",
        "pick",
        "picks",
        "fewer_pixels",
        "container",
        "timecode",
        "data",
    )
    names += ("audio", "drop_audio_track", "use", "device", "playback_check", "playback_evidence")
    for name in names:
        value = getattr(args, name)
        for item in value if isinstance(value, list) else [value]:
            if item is not None:
                command += [f"--{name.replace('_', '-')}={item}"]
    return shell_join([*command, f"--preview-id={selection_id}"])


def with_commands(value: dict[str, Any]) -> dict[str, Any]:
    """Pair each `next` string with whether it runs as printed or which placeholders it needs."""
    placeholders = value.get("next_needs_values", [])
    commands = []
    for command in value.get("next", []):
        needs = [word for word in placeholders if word in command.split()]
        commands.append({"run": command, "ready": not needs, "needs": needs})
    commands += value.get("next_commands", [])
    return {**value, "next_commands": commands} if commands else value


def record_outcomes(output_root: Path, every: bool = False) -> dict[str, Any]:
    """What an archive run did to each file, from its saved manifest."""
    manifest = read_manifest(output_root)
    records = manifest["records"] if manifest else []
    statuses: dict[str, int] = {}
    for record in records:
        statuses[record["status"]] = statuses.get(record["status"], 0) + 1
    failed = [
        {"source": r["source"], "error": r.get("error", "")}
        for r in records
        if r["status"] == "failed"
    ]
    return {"statuses": statuses, "failed": failed, **({"all": records} if every else {})}


def require_sources(sources: list[Path]) -> None:
    for source in sources:
        if not source.exists():
            raise FileNotFoundError(errno.ENOENT, "Source path not found", str(source))


def closest_path(path: Path) -> str | None:
    """The sibling with the nearest name to a missing path."""
    try:
        names = [entry.name for entry in path.parent.iterdir()]
    except OSError:
        return None
    close = difflib.get_close_matches(path.name, names, 1)
    return str(path.parent / close[0]) if close else None


def skipped_work(result: dict[str, Any]) -> dict[str, Any]:
    """What was asked for and did not run; long FFmpeg reasons stay in results.json."""
    skipped = result.get("skipped", [])
    return {
        "skipped_count": len(skipped),
        "skipped": [
            {**item, "reason": str(item.get("reason", ""))[-300:]} for item in skipped[:20]
        ],
        "skipped_truncated": len(skipped) > 20,
        # FFmpeg reasons can quote footage metadata, which anyone could have written.
        "untrusted_fields": ["skipped[].reason"],
    }


class Parser(argparse.ArgumentParser):
    """With --json, a usage error is one JSON document too; the exit code stays 2."""

    def error(self, message: str):
        if "--json" not in sys.argv[1:]:
            super().error(message)
        command = self.prog
        document = {
            "reason": "usage_error",
            "message": message,
            "hint": f"`{command} --help` shows an example and every option.",
            "usage": " ".join(self.format_usage().split()),
            "next": [f"{command} --help"],
        }
        print(json.dumps(with_commands(document)), file=sys.stderr)
        raise SystemExit(2)


def failure(error: BaseException, argv: list[str]) -> dict[str, Any]:
    """Machine-readable failure for agents: a stable reason, the message, and commands to run next."""
    if isinstance(error, KeyboardInterrupt):
        reason = "interrupted"
    elif isinstance(error, subprocess.TimeoutExpired):
        reason = "timeout"
    elif isinstance(error, FileExistsError) and Path(str(error.filename)).name == ".lock":
        reason = "folder_locked"
    elif isinstance(error, OSError):
        reason = "file_error"
    elif isinstance(error, RuntimeError):
        reason = "tool_failed"
    else:
        reason = "invalid_input"
    retry = [arg for arg in argv if arg != "--json"]
    preflight = [arg for arg in retry if arg != "--execute"]
    command = retry[0] if retry else ""
    operation = retry[1] if len(retry) > 1 else ""
    # `next` holds only commands that fix or resume; a plain retry of a bad input is omitted.
    next_steps: list[str] = []
    if reason == "folder_locked":
        hint = (
            "Another ArchiveBench run holds this folder; wait for it to exit, then retry. "
            "A run that crashed on this computer is cleared automatically. When the lock stays (`running` is null), "
            "an older version, another computer or another container may have written the lock, or "
            "the drive cannot support automatic recovery: delete it only after checking that no "
            "run uses this folder."
        )
        next_steps = ["archivebench " + shlex.join(retry)]
    elif command == "contents" and reason == "interrupted":
        hint = "The result on stdout is partial. Rerun to scan the whole folder."
        next_steps = ["archivebench " + shlex.join(retry)]
    elif reason in ("interrupted", "timeout"):
        hint = "Rerun the same command; completed work is rechecked and reused."
        next_steps = ["archivebench " + shlex.join(retry)]
    elif command == "job" and operation == "create" and isinstance(error, FileExistsError):
        hint = "That job file exists; inspect it, or choose a new job path."
        next_steps = ["archivebench --json job inspect " + shlex.quote(str(error.filename))]
    elif command == "job" and isinstance(error, FileNotFoundError) and operation != "create":
        hint = (
            "No job file there. Create one: archivebench job create JOB.json --source FOLDER "
            "--output ARCHIVE --preset PRESET.json [--container mov --timecode preserve "
            "--data preserve --audio copy]"
        )
    elif command in ("job", "archive") and preflight != retry and reason == "tool_failed":
        hint = "Preflight again without --execute, then execute; completed files are rechecked."
        next_steps = ["archivebench " + shlex.join(preflight), "archivebench " + shlex.join(retry)]
    elif command == "benchmark" and reason == "tool_failed":
        hint = "Rerun with the same config and output to reuse checked measurements; changed sources need a new output."
        next_steps = ["archivebench " + shlex.join(retry)]
    else:
        hint = (
            "Fix the input named in the message; `archivebench "
            + (command or "")
            + " --help` lists the options."
        )
    message = str(error) or "Stopped before completion"
    details: dict[str, Any] = dict(error.details) if isinstance(error, DetailedError) else {}
    if isinstance(error, BadArgument):
        closest, value = details["closest"], details["value"]
        hint = "Pass one of the values in `valid`."
        if closest and value in retry:
            next_steps = [
                "archivebench --json "
                + shlex.join([str(closest) if arg == value else arg for arg in retry])
            ]
    elif reason == "folder_locked" and isinstance(error, OSError):
        lock = Path(str(error.filename))
        pid, running = lock_owner(lock.parent)
        details = {"lock": str(lock), "pid": pid, "running": running}
    elif isinstance(error, FileNotFoundError) and error.filename:
        missing = Path(str(error.filename))
        details = {"path": str(missing), "closest": closest_path(missing)}
        if "--preset" in retry or command == "preset":
            details["starter_presets"] = [str(path) for path in starter_paths()]
    elif isinstance(error, FileNotFoundError):
        tools = [tool for tool in ("ffmpeg", "ffprobe") if not shutil.which(tool)]
        if tools:
            details = {"missing_tools": tools}
            hint = "Install FFmpeg (with libvmaf) and put it on PATH, then check with doctor."
            next_steps = ["archivebench doctor"]
    elif details.get("cause") == "size_limit":
        hint = (
            "Ask the person to choose. The same command with a larger --size-limit-bytes, or "
            "without it, continues; finished files are rechecked and reused."
        )
    elif command == "cleanup" and "--output" in retry:
        hint = "Originals not listed in `deleted` are still there. Preview again before deleting."
        folder = retry[retry.index("--output") + 1 :][:1]
        next_steps = [shlex.join(["archivebench", "--json", "cleanup", "--output", *folder])]
    if command == "job" and operation != "create" and details.get("path") in retry:
        details["next_commands"] = [
            {
                "run": "archivebench --json job create JOB --source SOURCE --output ARCHIVE "
                "--preset PRESET",
                "ready": False,
                "needs": ["JOB", "SOURCE", "ARCHIVE", "PRESET"],
            }
        ]
    if reason == "tool_failed":
        # FFmpeg quotes footage metadata, which anyone could have written.
        details["untrusted_fields"] = ["message"]
    result: dict[str, Any] = {"reason": reason, "message": message, "hint": hint, **details}
    return with_commands({**result, "next": next_steps} if next_steps else result)


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(
        prog="archivebench",
        description="Local archival encoding benchmarks and offline reports.\n\n"
        f"Example: {EXAMPLES['bench']}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Machine output: results as one JSON document on stdout, progress on "
        'stderr; on failure the last line of stderr is one JSON document: {"reason", "message", "hint", "next", '
        '"next_commands": [{"run", "ready", "needs"}]}. Without it, some commands print text',
    )
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser(
        "setup", help="Guided clip selection and saved experiment configuration"
    )
    setup.add_argument(
        "--config",
        type=Path,
        default=Path("local-config.json"),
        help="New configuration file to write",
    )
    setup.add_argument(
        "--comparison",
        choices=("initial", "comprehensive"),
        default="initial",
        help="initial: at most two clips; comprehensive: wider coverage",
    )
    setup.add_argument(
        "--strategy",
        choices=("fixed", "tune"),
        default="fixed",
        help="Fixed settings by default; tune opts into VMAF target searches",
    )
    doctor = commands.add_parser(
        "doctor", help="Inspect hardware; optionally probe exact configured encode formats"
    )
    doctor.add_argument(
        "--config", type=Path, help="Probe this config with synthetic frames (30 seconds total)"
    )
    doctor.add_argument(
        "--refresh", action="store_true", help="Bypass cached capability observations"
    )
    scan = commands.add_parser(
        "scan",
        help="List eligible clips; proxies/generated archives excluded. With --identify, compare "
        "one clip with documented camera recording modes",
    )
    scan.add_argument("source", type=Path, help="Folder to search, or one clip with --identify")
    scan.add_argument(
        "--limit",
        type=int,
        help="List at most N clips, as {clips, count, truncated, next} instead of a bare array",
    )
    scan.add_argument(
        "--identify",
        action="store_true",
        help="Show one clip's facts, the camera manual modes that could match, and what you state, "
        "kept apart. It changes no setting, preset or file",
    )
    known = scan.add_argument_group("with --identify")
    known.add_argument("--camera", help="Camera model you used, such as DC-S5M2X")
    known.add_argument("--firmware", help="Camera firmware version, such as 3.2")
    known.add_argument(
        "--recorder",
        choices=("card", "external"),
        help="Recorded on the camera's card, or by an external recorder",
    )
    known.add_argument("--stated-mode", metavar="MODE", help="Mode id or name you believe it is")
    known.add_argument("--log-profile", help="Profile you know was used, such as V-Log")
    known.add_argument(
        "--gop-seconds",
        type=float,
        metavar="N",
        help="Also decode the first N seconds (3 to 10) to tell ALL-Intra from Long GOP",
    )
    contents = commands.add_parser(
        "contents",
        help="Preview what a finished project folder holds and what a smaller copy would free; "
        "changes nothing",
    )
    contents.add_argument("source", type=Path, help="Project folder (read only)")
    add_contents_arguments(contents)
    contents.add_argument(
        "--fit-reserve-bytes",
        type=int,
        metavar="BYTES",
        help="Also propose one option per group that fits on --destination, keeping this margin free",
    )
    contents.add_argument(
        "--fit-floor",
        type=float,
        metavar="VMAF",
        help="Propose only options whose measured sections all reach this score",
    )
    contents.add_argument(
        "--fit-delivery",
        metavar="WxH",
        help="Propose fewer pixels only where a later crop still fills this delivery size",
    )
    contents.add_argument(
        "--fit-position",
        nargs=2,
        type=float,
        metavar=("X", "Y"),
        help="Centre of that crop as shares of the picture as played, each between 0 and 1",
    )
    contents.add_argument(
        "--files", action="store_true", help="List every file with its group and reason"
    )
    explain = commands.add_parser(
        "explain",
        help="Explain a saved job or a folder preview as one versioned JSON document for any "
        "agent; redacted by default and sends nothing",
    )
    explain.add_argument("operation", help="job, contents or record")
    explain.add_argument(
        "target",
        type=Path,
        nargs="?",
        help="Job file for job; project folder for contents; run or archive folder for record",
    )
    explain.add_argument(
        "--full-paths", action="store_true", help="Include paths, file names and error texts"
    )
    add_contents_arguments(explain)
    copies = commands.add_parser(
        "copies",
        help="List identical files and copies that archive records know; changes nothing",
    )
    copies.add_argument("source", type=Path, help="Folder (read only)")
    copies.add_argument(
        "--records",
        type=Path,
        action="append",
        metavar="FOLDER",
        help="Archive output or recovery folder elsewhere, repeatable",
    )
    marked = commands.add_parser(
        "selections",
        help="Show what your marks and an editor's timeline say about each file; changes nothing",
    )
    marked.add_argument("source", type=Path, help="Project folder (read only)")
    marked.add_argument(
        "--marks", type=Path, metavar="LIST.json", help="Your saved decision list of marks"
    )
    marked.add_argument(
        "--edit", type=Path, metavar="EDIT.otio", help="OpenTimelineIO export of one edit"
    )
    reframing = commands.add_parser(
        "reframe",
        help="Show what room each picture size leaves to crop for a delivery size; changes nothing",
    )
    reframing.add_argument("source", type=Path, help="One clip or a folder (read only)")
    reframing.add_argument(
        "--delivery",
        required=True,
        metavar="WxH",
        help="Delivery size in pixels, such as 1080x1920",
    )
    reframing.add_argument(
        "--position",
        nargs=2,
        type=float,
        metavar=("X", "Y"),
        help="Crop centre as shares of the picture as played, each between 0 and 1",
    )
    reframing.add_argument(
        "--compare",
        nargs="+",
        default=[],
        metavar="SIZE",
        help="Also show these smaller sizes: 2160p 1440p 1080p 720p (default: source only)",
    )
    reframing.add_argument(
        "--keep",
        action="append",
        default=[],
        metavar="FILE",
        help="Protected original, as a path inside the folder; repeatable",
    )
    reframing.add_argument(
        "--preset",
        type=Path,
        action="append",
        help="Measured preset, one per picture size, for its forecast of bytes; repeatable",
    )
    reframing.add_argument(
        "--preview",
        type=Path,
        metavar="FOLDER",
        help="Write one still of one clip per size, cropped and scaled to the delivery",
    )
    reframing.add_argument(
        "--at", type=float, default=0, metavar="SECONDS", help="Where the preview still is taken"
    )
    bench = commands.add_parser("benchmark", help="Run or resume a saved experiment")
    bench.add_argument("config", type=Path, help="Saved configuration from setup")
    bench.add_argument("--output", type=Path, required=True, help="Run folder; reuse it to resume")
    plan = commands.add_parser(
        "plan", help="Show saved experiment choices and bounds without encoding"
    )
    plan.add_argument("config", type=Path, help="Saved configuration from setup")
    status = commands.add_parser("status", help="Show progress and completed measurements")
    status.add_argument("output", type=Path, help="Run folder")
    report = commands.add_parser(
        "report", help="Regenerate HTML/CSV/Markdown from existing results"
    )
    report.add_argument("results", type=Path, help="results.json of a run")
    batch = commands.add_parser("archive", help="Review or execute optional archive starter runner")
    batch.add_argument("--source", type=Path, required=True, help="Folder of originals (read only)")
    batch.add_argument(
        "--output", type=Path, required=True, help="Archive folder; must not contain --source"
    )
    batch.add_argument(
        "--settings", type=Path, required=True, help="Preset or exported settings JSON"
    )
    batch.add_argument(
        "--execute", action="store_true", help="Encode; without it only the review list prints"
    )
    clean = commands.add_parser(
        "cleanup", help="Separate verified-original cleanup; dry-run by default"
    )
    clean.add_argument("--output", type=Path, required=True, help="Finished archive folder")
    clean.add_argument(
        "--execute",
        action="store_true",
        help="Permanently delete (no undo); without it only the preview prints",
    )
    clean.add_argument(
        "--reviewed",
        action="store_true",
        help="Approve permanent deletion of the listed originals; job acceptance is separate",
    )
    clean.add_argument(
        "--preview-id",
        help="The preview's preview_id; refuses to delete if the files changed since that preview",
    )
    preset = commands.add_parser(
        "preset", help="Import, inspect or export portable archive presets"
    )
    preset.add_argument(
        "operation",
        choices=("list", "import", "inspect", "export"),
        help="list: built-in starters; inspect: check one; import/export: write one to --output",
    )
    preset.add_argument(
        "document", type=Path, nargs="?", help="Preset or settings JSON; not used by list"
    )
    preset.add_argument("--output", type=Path, help="import/export: new file to write")
    preset.add_argument("--name", default="", help="import: preset name")
    preset.add_argument("--description", default="", help="import: why these settings")
    preset.add_argument(
        "--context", type=Path, help="Optional actual compatibility and footage observations"
    )
    job = commands.add_parser(
        "job",
        help="Create, inspect or run reusable archive folder jobs",
        description="Archive a project folder with a saved preset. Originals are never changed; "
        "cleanup is a separate command.",
        epilog=JOB_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    job.add_argument(
        "operation",
        choices=("create", "inspect", "run"),
        help="create: save a new job file; inspect: preflight every file and summarize what "
        "will be encoded or kept and why; run: preflight, then encode with --execute",
    )
    job.add_argument(
        "config",
        type=Path,
        help="Job JSON path: create writes a new file there; inspect and run read it",
    )
    job.add_argument("--source", type=Path, help="create: project folder to archive (read only)")
    job.add_argument(
        "--output", type=Path, help="create: archive folder; must not contain --source"
    )
    job.add_argument(
        "--preset", type=Path, help="create: preset JSON (see `archivebench preset list`)"
    )
    job.add_argument(
        "--exceptions",
        type=Path,
        help="create: JSON list of {path, action: keep-original|stronger-setting} file exceptions",
    )
    job.add_argument(
        "--client-rules",
        type=Path,
        metavar="RULES.json",
        help="create: make one client's rules part of the job; nothing overrides them later",
    )
    add_policy_arguments(job, "create: ")
    add_choice_arguments(job, "create: ")
    job.add_argument(
        "--preview-id",
        help="create: ID of the contents preview you chose from; refuses if its files changed",
    )
    job.add_argument(
        "--files",
        action="store_true",
        help="inspect/run: include per-file detail (with --json: a files list)",
    )
    job.add_argument(
        "--execute", action="store_true", help="run: encode and verify after preflight"
    )
    job.add_argument(
        "--accept-uncertain-suitability",
        action="store_true",
        help="Explicitly accept untested preset suitability for the preflighted job; no visual or deletion approval",
    )
    job.add_argument(
        "--records",
        type=Path,
        action="append",
        metavar="FOLDER",
        help="create/inspect: archive elsewhere that may know a selected file as its compressed "
        "copy, repeatable; only for a warning",
    )
    job.add_argument(
        "--size-limit-bytes",
        type=int,
        metavar="BYTES",
        help="run: stop before the next file when the finished archive files plus the estimate for "
        "the rest pass this size. Run again with another limit, or none, to continue",
    )
    review = commands.add_parser(
        "review", help="Launch exact native comparison or save user visual decisions"
    )
    review.add_argument(
        "operation",
        choices=("inspect", "launch", "record", "prepare"),
        help="inspect: list trials or one pair; launch: open the viewer; prepare: make browser stills and previews; record: save the user's decision",
    )
    review.add_argument(
        "--seconds", type=float, default=120, help="Selected review preparation allowance"
    )
    review.add_argument("--results", type=Path, required=True, help="results.json of a run")
    review.add_argument("--trial", help="Trial id from results.json")
    review.add_argument("--viewer", default="video-compare", help="launch: viewer program")
    review.add_argument(
        "--display-bits", type=int, choices=(8, 10), default=8, help="launch: display bit depth"
    )
    review.add_argument(
        "--decision", choices=("accept", "reject"), help="record: what the user decided"
    )
    review.add_argument("--reviewer", default="", help="record: who looked")
    review.add_argument(
        "--method",
        choices=("native", "browser", "editor"),
        default="native",
        help="record: how they looked",
    )
    review.add_argument("--objections", default="", help="Comma-separated sample-relative seconds")
    review.add_argument("--note", default="", help="record: the user's reason")
    recover = commands.add_parser("recovery", help="Export, recheck or search portable inventories")
    actions = recover.add_subparsers(dest="operation", required=True, help="Inventory action")
    export = actions.add_parser("export", help="Create a new recovery folder beside your archives")
    export.add_argument("archive", type=Path, help="Root of the finished archive")
    export.add_argument("bundle", type=Path, help="New recovery folder")
    export.add_argument("--project", required=True, help="Project name for local searches")
    export.add_argument("--assets-from", type=Path, help="Root for explicitly listed companions")
    export.add_argument(
        "--asset", action="append", default=[], help="One relative file, repeatable"
    )
    export.add_argument(
        "--sha256-list", action="store_true", help="Also write SHA-256 lists for built-in tools"
    )
    check = actions.add_parser("check", help="Check inventoried files on this or another drive")
    check.add_argument("bundle", type=Path, help="Existing recovery folder")
    check.add_argument("archive", type=Path, help="Current root of the archived files")
    state = actions.add_parser(
        "health", help="Show what is verified now and earlier; writes only with --record"
    )
    state.add_argument("bundle", type=Path, help="Existing recovery folder")
    state.add_argument("archive", type=Path, help="Current root of the archived files")
    state.add_argument(
        "--record", action="store_true", help="Add a dated record to the recovery folder"
    )
    state.add_argument("--next-review", metavar="YYYY-MM-DD", help="With --record: check again by")
    state.add_argument(
        "--decode", action="store_true", help="Also decode every archived file with FFmpeg"
    )
    state.add_argument("--copy", metavar="NAME", help='Your own name for this copy, e.g. "Drive B"')
    rehearsal = actions.add_parser(
        "rehearse", help="Copy chosen files to a new folder and check their hashes there"
    )
    rehearsal.add_argument("bundle", type=Path, help="Existing recovery folder")
    rehearsal.add_argument("archive", type=Path, help="Current root of the archived files")
    rehearsal.add_argument("target", type=Path, help="New or empty folder")
    rehearsal.add_argument(
        "--file",
        action="append",
        required=True,
        help="Original's name as inventoried, or companions/NAME; repeatable",
    )
    history = actions.add_parser(
        "history", help="Search recovery folders directly under a directory"
    )
    history.add_argument("directory", type=Path, help="Parent of the recovery folders")
    history.add_argument("--search", default="", help="Filter by project name")
    for action in actions.choices.values():
        action.add_argument(
            "--json", action="store_true", default=argparse.SUPPRESS, help="Machine output"
        )
    acceptance = commands.add_parser(
        "acceptance", help="Inspect job mapping or record review/quality-tradeoff acceptance"
    )
    acceptance.add_argument(
        "operation",
        choices=("inspect", "record"),
        help="inspect: map originals to replacements and list gaps; record: save the user's decision",
    )
    acceptance.add_argument("--output", type=Path, required=True, help="Finished archive folder")
    acceptance.add_argument(
        "--kind",
        choices=("visual", "editor", "quality-tradeoff"),
        help="record: looked at it, reopened it in an editor, or accepted the tradeoff without inspection",
    )
    acceptance.add_argument(
        "--decision", choices=("accept", "reject"), help="record: what the user decided"
    )
    acceptance.add_argument("--reviewer", default="", help="record: who decided")
    acceptance.add_argument("--editor", default="", help="Editor name and version")
    acceptance.add_argument("--project-copy", default="", help="Reviewed separate project copy")
    acceptance.add_argument("--note", default="", help="record: the user's reason (required)")
    acceptance.add_argument(
        "--unmet-requirement",
        action="append",
        default=[],
        help="record: something the replacement lost; repeatable; blocks acceptance",
    )
    problems.add_arguments(
        commands.add_parser(
            "problem", help="Report a problem with an archived clip; changes nothing else"
        )
    )
    clients.add_arguments(
        commands.add_parser(
            "client", help="Check a plan against one client's rules, or preview what to share"
        )
    )
    totals = commands.add_parser(
        "overview", help="Add up the archive folders you name, from their saved records (read-only)"
    )
    totals.add_argument("folders", type=Path, nargs="+", help="Archive folders")
    totals.add_argument(
        "--redact",
        action="store_true",
        help="Make a report for a client: counts, sizes and dates, no paths, names or notes",
    )
    totals.add_argument(
        "--clients", type=Path, help='JSON file that names a client per folder: {"folder": "name"}'
    )
    totals.add_argument("--client", help="Report on this client's folders only; needs --clients")
    matrix = commands.add_parser(
        "matrix",
        help="Inspect Hardware x Format compatibility matrix for footage",
    )
    matrix.add_argument("sources", type=Path, nargs="+", help="Clips or folders")
    matrix.add_argument("--refresh", action="store_true", help="Ignore cached probe results")
    matrix.add_argument(
        "--probe",
        action="store_true",
        help="Try each format with synthetic frames (30 seconds total)",
    )
    matrix.add_argument(
        "--all",
        action="store_true",
        dest="show_all",
        help="Include unsupported and unknown-only encoders in output",
    )
    scenes_cmd = commands.add_parser(
        "scenes",
        help="Auto-suggest non-overlapping sample scenes from footage",
    )
    scenes_cmd.add_argument("sources", type=Path, nargs="+", help="Clips or folders")
    scenes_cmd.add_argument(
        "--count",
        type=int,
        default=3,
        help="Number of scenes, 1 to 6. From 2 up, the darkest and grainiest sections can add one each (six in all)",
    )
    scenes_cmd.add_argument(
        "--sample-seconds", type=float, default=5.0, help="Length of each scene"
    )
    scenes_cmd.add_argument(
        "--thumbnails",
        action="store_true",
        help="Include base64 JPEG thumbnails in --json output",
    )
    pbench = commands.add_parser(
        "bench",
        help="Run, upgrade, or refine a progressive benchmark and build a Preset Pack",
    )
    pbench.add_argument(
        "sources", type=Path, nargs="*", help="Clips or folders; not used with --refine"
    )
    pbench.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Run folder; reuse it to upgrade depth from cached encodes",
    )
    pbench.add_argument(
        "--depth",
        choices=("scout", "quick", "standard", "thorough"),
        help="Defaults to quick, or thorough with a goal. Use the same --output to go deeper",
    )
    pbench.add_argument(
        "--goal",
        choices=("check", "smallest", "fastest"),
        help="Search one goal with full scoring and fresh validation",
    )
    pbench.add_argument(
        "--search",
        metavar="bayesian",
        help="For smallest or fastest, try the highest expected improvement per second",
    )
    pbench.add_argument(
        "--min-improvement-pct",
        type=float,
        help="Bayesian only. Minimum expected reduction in best passing bytes or encode seconds (0–100%%, default 0)",
    )
    pbench.add_argument(
        "--prior-run",
        type=Path,
        help="Suggest a Bayesian starting setting from compatible tuning data in RUN or results.json",
    )
    pbench.add_argument(
        "--preset",
        type=Path,
        help="Use this preset's encoder, effort and format. Defaults to --goal check",
    )
    pbench.add_argument(
        "--floor", type=float, help="Minimum VMAF on every section for a single goal (default 93)"
    )
    pbench.add_argument(
        "--max-gib-hour", type=float, help="Maximum measured video GiB per hour on tuning samples"
    )
    pbench.add_argument(
        "--purpose",
        choices=("keep", "edit", "client"),
        help="Start from compatible local calibration history",
    )
    pbench.add_argument("--budget", type=float, help="Wall-clock allowance in minutes")
    pbench.add_argument(
        "--lane",
        action="append",
        dest="lanes",
        help="Format lane id (e.g. match-source, 420-10-original)",
    )
    pbench.add_argument(
        "--encoder",
        action="append",
        dest="encoders",
        help="FFmpeg encoder name, repeatable (see `archivebench --json matrix SOURCE`)",
    )
    pbench.add_argument(
        "--all-encoders",
        action="store_true",
        help="Sweep every installed encoder instead of the smart hardware-first default set",
    )
    pbench.add_argument(
        "--effort",
        action="append",
        dest="efforts",
        choices=("fast", "balanced", "compact"),
        help="Encoder speed profile, repeatable",
    )
    pbench.add_argument("--sample-seconds", type=float, default=5.0, help="Length of each scene")
    pbench.add_argument(
        "--scenes",
        type=int,
        help="Tuning sections (default one, up to three for a single goal). From 2 up, the darkest and grainiest sections can add one each (six in all)",
    )
    pbench.add_argument(
        "--scoring",
        choices=("auto", "vmaf", "fast"),
        default="auto",
        help="Scoring backend: auto (GPU VMAF if available), vmaf (CPU), or fast (XPSNR pre-screen then VMAF finalists)",
    )
    pbench.add_argument(
        "--full",
        action="store_true",
        help="With --json, keep the parts of preset_pack that repeat other fields",
    )
    pbench.add_argument(
        "--refine",
        help="Refine one point in an existing progressive run: variant:encoder:effort:quality",
    )
    pbench.add_argument(
        "--project-hours",
        type=float,
        help="Bayesian only. Hours of footage in the whole project, for the payback advice",
    )
    timed = commands.add_parser(
        "timing", help="Check past time predictions and read stage times from saved runs"
    )
    timed.add_argument("runs", type=Path, nargs="*", help="Run folders or results.json files")
    optimize = commands.add_parser(
        "optimize", help="Compare measured tradeoffs without changing a run"
    )
    optimize.add_argument("run", type=Path, help="Run directory or results.json")
    optimize.add_argument("--quality-floor", type=float, help="Minimum VMAF on every section")
    optimize.add_argument(
        "--tolerance",
        type=float,
        help="Maximum VMAF loss from the best eligible setting for all choices (default 0.5)",
    )
    optimize.add_argument(
        "--priority", choices=optimization.PRIORITIES, help="How to rank eligible settings"
    )
    optimize.add_argument("--max-hours-per-hour", type=float, help="Encoding hours per source hour")
    optimize.add_argument(
        "--min-saving-pct", type=float, help="Minimum estimated video savings vs original (percent)"
    )
    optimize.add_argument(
        "--max-minutes-per-gib",
        type=float,
        help="Extra minutes per GiB saved vs the fastest eligible setting",
    )
    optimize.add_argument(
        "--load-preferences",
        choices=PURPOSES,
        help="Use this purpose's local limits and priorities",
    )
    optimize.add_argument(
        "--save-preferences", choices=PURPOSES, help="Save only these preferences locally"
    )
    pack = commands.add_parser(
        "pack",
        help="Build or save a 4-slot Preset Pack from progressive benchmark results.json",
    )
    pack.add_argument("results", type=Path, help="results.json of a bench run")
    pack.add_argument("--save", type=Path, dest="save_dir", help="Preset library directory")
    pack.add_argument(
        "--slots", help="Comma-separated slot ids (max_quality,balanced,smallest,fastest)"
    )
    pack.add_argument("--variant", help="Optional variant id to save from")
    pack.add_argument(
        "--quality-floor",
        type=float,
        dest="quality_floor",
        help="Optional personal VMAF floor (75-99) to re-target Preset Pack slots",
    )
    pack.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace a preset file of the same name (no undo) instead of numbering the new one",
    )
    cal = commands.add_parser(
        "calibrate",
        help="Prepare the quality slider's moving clips or apply a personal VMAF floor",
    )
    cal.add_argument(
        "operation",
        choices=("prepare", "apply", "profile"),
        help="prepare: make the clips; apply: set --floor on a run; profile: show or --clear the saved floor",
    )
    cal.add_argument("results", type=Path, nargs="?", help="results.json of a bench run")
    cal.add_argument("--floor", type=float, help="Personal VMAF floor (75-99) for apply")
    cal.add_argument("--save-profile", action="store_true", help="Save floor to user eye profile")
    cal.add_argument("--clear", action="store_true", help="Clear saved profile (operation=profile)")
    ws = commands.add_parser(
        "workspace",
        help="Create, inspect, sync, or record into an ICM ArchiveBench workspace folder",
    )
    ws.add_argument(
        "operation",
        choices=("init", "status", "sync", "record-bench", "record-job"),
        help="init: create; status: inspect; sync: rebuild indexes; record-*: add a run or job",
    )
    ws.add_argument("folder", type=Path, help="Workspace folder")
    ws.add_argument("--name", default="ArchiveBench Workspace", help="init: workspace name")
    ws.add_argument("--results", type=Path, help="results.json for record-bench")
    ws.add_argument("--camera", help="Camera profile slug for record-bench")
    ws.add_argument("--no-presets", action="store_true", help="Skip saving presets on record-bench")
    ws.add_argument("--job", type=Path, help="Job JSON path for record-job")
    ws.add_argument("--shoot", help="Shoot slug for record-job")
    ownership = commands.add_parser(
        "ownership",
        help="Compare keeping, adding a viewing copy and replacing originals from your own assumptions (read-only)",
    )
    ownership.add_argument("assumptions", type=Path, help="JSON file of your own assumptions")
    add_suggest_parser(commands)
    offload = commands.add_parser(
        "offload",
        help="Calculate whether another computer would finish a job sooner; sends nothing",
    )
    offload.add_argument("numbers", type=Path, help="JSON file of your own numbers")
    add_replay_parser(commands)
    evidence = commands.add_parser(
        "evidence",
        help="Keep a private index of saved runs and archive jobs, per client or project",
        description="Index facts from runs and archive jobs you name. Nothing is recorded unless "
        "you import it, and the saved runs and jobs are never changed.",
    )
    actions = evidence.add_subparsers(dest="operation", required=True, help="What to do")
    for name, summary in (
        ("import", "Copy facts from saved runs and archive jobs into one scope"),
        ("list", "Show the scopes, or one scope's documents and how its measurements relate"),
        ("inspect", "Show every stored fact of one document"),
        ("export", "Print the stored facts as JSON, or write them to a new file"),
        ("correct", "Record a correction of one fact; the original stays"),
        ("retract", "Withdraw a correction"),
        ("forget", "Remove one scope and refuse it later; a preview unless --execute"),
        ("rebuild", "Empty the index, keeping the forget list; a preview unless --execute"),
    ):
        action = actions.add_parser(name, help=summary, description=summary)
        action.add_argument(
            "--json", action="store_true", default=argparse.SUPPRESS, help="Machine output"
        )
        if name == "import":
            action.add_argument(
                "sources",
                type=Path,
                nargs="+",
                help="Run folder, archive folder, or saved job JSON",
            )
        if name in ("inspect", "correct", "retract"):
            action.add_argument("document", help="Document id from `evidence list --scope`")
        if name == "correct":
            action.add_argument(
                "field", help='A fact from inspect, such as "facts.settings.quality"'
            )
            action.add_argument("value", help='A number, a known word, true, false or "unknown"')
            action.add_argument("--reference", help='One observation, such as "trials/1"')
        if name == "retract":
            action.add_argument("correction", type=int, help="Correction id from inspect")
        if name == "export":
            chosen = action.add_mutually_exclusive_group(required=True)
            chosen.add_argument(
                "--scope", action="append", help="Client or project name; repeat for more"
            )
            chosen.add_argument(
                "--all-scopes", action="store_true", help="Every scope, each kept separate"
            )
            action.add_argument("--output", type=Path, help="New JSON file to write")
        elif name != "rebuild":
            action.add_argument(
                "--scope",
                required=name in ("import", "inspect", "correct", "retract", "forget"),
                help="Client or project name that keeps this evidence apart",
            )
        if name == "import":
            action.add_argument(
                "--readd",
                action="store_true",
                help="Take back a scope or evidence that was forgotten",
            )
        if name in ("forget", "rebuild"):
            action.add_argument(
                "--execute", action="store_true", help="Do it; without it only the preview prints"
            )
            action.add_argument("--preview-id", help="The preview's preview_id; needs --execute")
    defects = commands.add_parser(
        "defects",
        help="Compare a source section with its encode: what was there and what the encode added",
        description="Measure blocking, softening, banding, tone, colour and temporal change on "
        "matching frames. Read-only and advisory: no score, approval or cleanup.",
    )
    defects.add_argument("source", type=Path, help="Original clip")
    defects.add_argument("encode", type=Path, help="Encode of that section")
    defects.add_argument(
        "--start", type=float, default=0, help="Source seconds where the encode begins"
    )
    defects.add_argument(
        "--seconds", type=float, help="Length of the section; default: to the end of the source"
    )
    look = commands.add_parser(
        "look",
        help="Apply one LUT and stress chain to a source section and its encode",
        description="Report how much source and encode differ under the same LUT and stress "
        "steps. Read-only: values, no verdict, never mixed with scores or a run.",
    )
    look.add_argument("source", type=Path, help="Original clip")
    look.add_argument("encode", type=Path, help="Encode of that section")
    look.add_argument("--start", type=float, default=0, help="Source seconds where it begins")
    look.add_argument("--seconds", type=float, help="Length of the section; default: to the end")
    look.add_argument("--lut", type=Path, help="3D LUT file applied to both sides")
    look.add_argument("--lut-kind", choices=("technical", "look"), help="What the LUT does")
    look.add_argument(
        "--source-state", choices=("original", "baked-look", "finished-export"), help="Your word"
    )
    look.add_argument(
        "--transfer",
        choices=("bt709", "smpte170m", "iec61966-2-1", "bt2020-10", "vlog", "other-log"),
        help="Your word, for an untagged source",
    )
    look.add_argument(
        "--matrix",
        choices=("bt709", "smpte170m", "bt470bg", "bt2020nc"),
        help="Your word, for an untagged source",
    )
    look.add_argument("--range", choices=("tv", "pc"), help="Your word, for an untagged source")
    look.add_argument(
        "--allow-double-transform",
        action="store_true",
        help="Apply a technical LUT to a source you stated as graded",
    )
    for command in (defects, look):
        command.add_argument(
            "--views",
            type=Path,
            help="New folder for an offline page of source and encode at the worst moments",
        )
        command.add_argument(
            "--save", type=Path, help="New file for the values, with file hashes and tool versions"
        )
    ui = commands.add_parser(
        "ui",
        help="Launch the local ArchiveBench Web UI",
    )
    ui.add_argument(
        "--host",
        default="127.0.0.1",
        help="Address to listen on; others can reach any other value than the default",
    )
    ui.add_argument(
        "--port", type=int, default=8765, help="Port; a free one is used when it is taken"
    )
    ui.add_argument("--preset-directory", type=Path, help="Preset library folder")
    ui.add_argument("--run", type=Path, dest="run_dir", help="Preload an existing benchmark run")
    ui.add_argument(
        "--view",
        choices=("projects", "bench", "library", "archive", "cleanup"),
        default="projects",
        help="First screen",
    )
    ui.add_argument("--no-browser", action="store_true", help="Do not open a browser")
    ui.add_argument("paths", type=Path, nargs="*", help="Clips or folders to preload")
    for name, command in commands.choices.items():
        summary = command.description or next(
            action.help for action in commands._choices_actions if action.dest == name
        )
        command.description = f"Example: {EXAMPLES[name]}\n\n{summary}"
        command.formatter_class = argparse.RawDescriptionHelpFormatter
        # Agents often put --json after the command; accept it there too.
        command.add_argument(
            "--json", action="store_true", default=argparse.SUPPRESS, help="Machine output"
        )
    return parser


def add_suggest_parser(commands: Any) -> None:
    summary = "Order one client's past settings as fresh tests for a clip and a goal (read-only)"
    action = commands.add_parser("suggest", help=summary, description=summary)
    action.add_argument("clip", type=Path, help="Video clip to test next")
    action.add_argument("--scope", required=True, help="Client or project whose evidence to use")
    action.add_argument(
        "--goal", required=True, choices=("smallest", "fastest"), help="What to order by"
    )
    action.add_argument("--floor", type=float, default=93, help="Minimum VMAF (default 93)")
    action.add_argument("--preset", type=Path, help="Your own saved preset; it is listed first")
    action.add_argument("--as-of", help="Ignore evidence imported after this ISO time")
    action.add_argument(
        "--10-bit", dest="ten_bit", action="store_true", help="Only settings that write 10-bit"
    )
    action.add_argument(
        "--this-computer",
        action="store_true",
        help="Only encoders that pass a short test encode here",
    )
    action.add_argument("--purpose", choices=PURPOSES, help="Only results for this purpose")
    action.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg executable")
    action.add_argument("--ffprobe", default="ffprobe", help="ffprobe executable")


def run_suggest(args: argparse.Namespace, emit: Callable[[Any], None]) -> None:
    from .suggest import suggest

    names = ("goal", "floor", "preset", "as_of", "ffmpeg", "ffprobe")
    names += ("ten_bit", "this_computer", "purpose")
    emit(suggest(args.clip, args.scope, **{name: getattr(args, name) for name in names}))


def add_replay_parser(commands: Any) -> None:
    summary = "Check on saved results whether past evidence orders settings well (read-only)"
    action = commands.add_parser("replay", help=summary, description=summary)
    action.add_argument("--scope", required=True, help="Client or project whose evidence to use")
    action.add_argument(
        "--goal", required=True, choices=("smallest", "fastest"), help="What counts as best"
    )
    action.add_argument("--floor", type=float, default=93, help="Minimum VMAF (default 93)")


def run_evidence(args: argparse.Namespace, emit: Callable[[Any], None]) -> None:
    from . import evidence

    command = ["archivebench", "--json", "evidence"]
    if args.operation == "import":
        value = evidence.import_evidence(args.scope, args.sources, args.readd)
        emit({**value, "next": [shlex.join([*command, "list", "--scope", value["scope"]])]})
    elif args.operation == "list":
        emit(evidence.list_documents(args.scope) if args.scope else evidence.list_scopes())
    elif args.operation == "inspect":
        emit(evidence.inspect_document(args.scope, args.document))
    elif args.operation == "correct":
        given = args.value
        with contextlib.suppress(ValueError):
            parsed = json.loads(given)
            # Only numbers, true and false; other text stays a word.
            given = parsed if isinstance(parsed, (int, float)) else given
        given = None if given == "unknown" else given
        target = (args.scope, args.document, args.field)
        emit(evidence.correct(*target, given, args.reference))
    elif args.operation == "retract":
        emit(evidence.retract(args.scope, args.document, args.correction))
    elif args.operation == "export":
        value = evidence.export(None if args.all_scopes else args.scope)
        if args.output:
            text = json.dumps(value, indent=2)
            try:
                stream = args.output.open("x", encoding="utf-8")
            except FileExistsError:
                raise ValueError("Choose a new --output path") from None
            with stream:
                stream.write(text)
            counts = {item["scope"]: len(item["documents"]) for item in value["scopes"]}
            emit({"export": str(args.output), "documents": counts})
        else:
            emit(value)
    else:
        if args.execute != bool(args.preview_id):
            raise ValueError("Preview first, then pass --execute with that preview's --preview-id")
        warnings = []
        if args.operation == "forget":
            value = evidence.forget(args.scope, args.preview_id)
            again = ["forget", "--scope", value["scope"]]
            if not value["documents"]:
                warnings.append("Nothing is indexed under that name; it is only refused later.")
        else:
            value = evidence.rebuild(args.preview_id)
            again = ["rebuild"]
            if value["forget_list"] == "unreadable":
                warnings.append(
                    "This older index holds its own forget list, which cannot be read, so scopes "
                    "forgotten with it would be accepted again. Run `evidence forget` for each of "
                    "them after the rebuild."
                )
            elif value["forget_list"] == "missing":
                warnings.append(
                    "The forget list file is not there. If you forgot scopes, restore it before "
                    "you approve. Otherwise forgotten evidence is accepted again until you run "
                    "`evidence forget` for each of them after the rebuild."
                )
            elif value["forget_list"] != "kept":
                warnings.append(
                    "Forgotten scope names stay refused, but this version cannot recognize their "
                    "evidence under another scope name."
                )
            if value["corrections_kept"] is None:
                warnings.append("Corrections in this index cannot be read and will be lost.")
        value["warnings"] = warnings
        if not value["executed"]:
            # Kept out of `next`: it needs a person's yes to this exact preview.
            approve = ["--execute", "--preview-id", value["preview_id"]]
            value["next_commands"] = [
                {
                    "run": shlex.join([*command, *again, *approve]),
                    "ready": False,
                    "needs": ["the owner's approval of this preview"],
                    "irreversible": True,
                }
            ]
        elif args.operation == "rebuild":
            value["next_commands"] = [
                {
                    "run": shlex.join([*command, "import", "SOURCE", "--scope", item["scope"]]),
                    "ready": False,
                    "needs": ["SOURCE"],
                }
                for item in value["scopes_removed"] or []
            ]
        emit(value)


def run_explain(args: argparse.Namespace) -> dict[str, Any]:
    from . import explain

    explain.require_operation(args.operation)
    if args.target is None:
        raise ValueError("Name the job file, project folder or finished folder to explain")
    require_sources([args.target])
    if args.operation != "contents":
        preview = argparse.ArgumentParser(add_help=False)
        add_contents_arguments(preview)
        if any(getattr(args, action.dest) is not None for action in preview._actions):
            raise ValueError(
                "Preview options apply to explain contents only; the saved job's settings apply"
            )
    if args.operation == "record":
        if args.full_paths:
            raise ValueError("explain record never holds paths or file names; leave it out")
        return explain.explain_record(args.target)
    if args.operation == "job":
        return explain.explain_job(args.target, full_paths=args.full_paths)
    return explain.explain_contents(
        args.target,
        full_paths=args.full_paths,
        copy_gb=args.copy_gb,
        copy_of=args.copy_of,
        destination=args.destination,
        **choice_inputs(args),
    )


def main() -> None:
    args = build_parser().parse_args()
    stdout = sys.stdout

    def emit(value: Any) -> None:
        """Print the command's one result document."""
        document = with_commands(value) if isinstance(value, dict) else value
        print(json.dumps(document, indent=2), file=stdout, flush=True)

    # With --json, stdout carries only what `emit` prints; prose and progress go to stderr.
    with contextlib.redirect_stdout(sys.stderr if args.json else stdout):
        run_command(args, emit)


def run_command(args: argparse.Namespace, emit: Callable[[Any], None]) -> None:
    try:
        if args.command == "recovery":
            if args.operation == "export":
                result = archive_recovery.export_inventory(
                    args.archive,
                    args.bundle,
                    args.project,
                    args.assets_from,
                    args.asset,
                    args.sha256_list,
                )
            elif args.operation == "check":
                result = archive_recovery.recheck(args.bundle, args.archive)
            elif args.operation == "health":
                result = health.check(
                    args.bundle,
                    args.archive,
                    args.record,
                    args.next_review,
                    args.decode,
                    args.copy,
                )
            elif args.operation == "rehearse":
                result = health.rehearse(args.bundle, args.archive, args.target, args.file)
            else:
                result = archive_recovery.history(args.directory, args.search)
            emit(result)
            if result.get("ok") is False:
                raise SystemExit(1)
        elif args.command == "acceptance":
            value = (
                inspect_acceptance(args.output)
                if args.operation == "inspect"
                else record_acceptance(
                    args.output,
                    args.kind,
                    args.decision,
                    args.reviewer,
                    editor=args.editor,
                    project_copy=args.project_copy,
                    note=args.note,
                    unmet_requirements=args.unmet_requirement,
                )
            )
            emit(value)
        elif args.command == "problem":
            emit(problems.run_command(args))
        elif args.command == "client":
            value = clients.run_command(args)
            emit(value)
            if value.get("ok") is False:
                raise SystemExit(1)
        elif args.command == "overview":
            folders, client = args.folders, args.client
            named = archive_overview.load_clients(args.clients) if args.clients else None
            if client is not None and named is None:
                raise ValueError("--client needs --clients")
            if named is not None and (args.redact or client is not None):
                folders, client = archive_overview.client_folders(folders, named, client)
            report = archive_overview.overview(folders, named)
            if args.redact:
                report = archive_overview.redacted(report, client)
            if args.json:
                emit(report)
            else:
                print(archive_overview.overview_text(report))
        elif args.command == "timing":
            from . import timing

            found = timing.report(args.runs)
            if args.json:
                emit(found)
            else:
                print(timing.report_text(found))
        elif args.command == "plan":
            config = json.loads(args.config.read_text(encoding="utf-8"))
            validate_config(config)
            emit(experiment_plan(config))
        elif args.command == "status":
            progress = args.output / "progress.json"
            results_path = args.output / "results.json"
            saved_result = None
            if progress.exists():
                value = json.loads(progress.read_text(encoding="utf-8"))
                if results_path.exists():
                    saved_result = json.loads(results_path.read_text(encoding="utf-8"))
            else:
                saved_result = json.loads(results_path.read_text(encoding="utf-8"))
                progress = results_path
                value = {
                    "status": saved_result.get("status", "unknown"),
                    "stage": saved_result.get("stage", "unknown"),
                    "completed_trials": len(saved_result.get("trials", [])),
                    "completed_screens": len(saved_result.get("screening", [])),
                    "remaining_work": "unknown; older run has no stage telemetry",
                }
            from datetime import datetime, timezone

            value["checkpoint_status"] = value.pop("status", "unknown")
            value["activity"] = "unknown"
            value["last_updated"] = (
                value.get("updated_at")
                or datetime.fromtimestamp(progress.stat().st_mtime, timezone.utc).isoformat()
            )
            value["activity_note"] = "Saved checkpoint. Current process activity is unknown."
            retry = "repeat the original command with the same output folder"
            if saved_result is not None:
                value["outcome"] = comparison_summary(saved_result)
                strategy = saved_result.get("strategy") or saved_result.get("config", {}).get(
                    "strategy"
                )
                if strategy == "progressive":
                    retry = (
                        "rerun archivebench bench with the original sources and options "
                        "and the same --output folder"
                    )
                else:
                    retry = "rerun archivebench benchmark with the same saved configuration and output folder"
            value["next_step"] = (
                "Open report.html if available, or regenerate it with archivebench report "
                "on this folder's results.json. Once the process has stopped, "
                f"{retry} to retry unfinished work. ArchiveBench checks completed measurements "
                "before reuse. Interrupted trials restart from the beginning."
            )
            emit(value)
        elif args.command == "job":
            create_flags = ("source", "output", "preset", "exceptions", "container")
            create_flags += ("timecode", "data", "audio", "drop_audio_track", "client_rules")
            choice_flags = ("prefer", "group", "pick", "picks")
            choice_flags += ("fewer_pixels", "use", "device", "playback_check", "playback_evidence")
            choice_flags += ("preview_id",)
            create_flags += choice_flags
            unused = (
                ("execute", "files", "accept_uncertain_suitability", "size_limit_bytes")
                if args.operation == "create"
                else create_flags
                + (("execute", "size_limit_bytes") if args.operation == "inspect" else ())
                + (("records",) if args.operation == "run" and args.execute else ())
            )
            ignored = [
                f"--{name.replace('_', '-')} has no effect on job {args.operation} and was ignored"
                + (
                    "; the saved job's settings apply. Create a new job to change them."
                    if name in create_flags
                    else "."
                )
                for name in unused
                if getattr(args, name) not in (None, False)
            ]
            for warning in ignored:
                print(f"Warning: {warning}", file=sys.stderr)
            require_sources(args.records or [])
            if args.operation == "create":
                if args.config.exists():
                    raise FileExistsError(errno.EEXIST, "Job file exists", str(args.config))
                choosing = bool(args.prefer or args.group or args.pick or args.picks)
                if not choosing and any(getattr(args, name) for name in choice_flags):
                    raise ValueError("Choose files with --prefer, --group or --pick first")
                if choosing and args.exceptions:
                    raise ValueError("Use --pick FILE=keep instead of --exceptions with choices")
                if not all((args.source, args.output, args.preset or choosing)):
                    raise ValueError("Supply --source, --output and --preset")
                exceptions = (
                    json.loads(args.exceptions.read_text(encoding="utf-8"))
                    if args.exceptions
                    else []
                )
                policies = job_policies(args)
                rules = (
                    clients.load_rules(args.client_rules)["rules"] if args.client_rules else None
                )
                if choosing:
                    # The preview decides, so the job holds exactly the files it showed.
                    inputs = choice_inputs(args)
                    preview = preview_contents(args.source, **inputs)
                    if preview["status"] == "interrupted":
                        raise KeyboardInterrupt
                    if args.preview_id and args.preview_id != preview["selection_id"]:
                        raise ValueError(
                            "The chosen files or their settings changed since the preview; run "
                            "archivebench contents again, check it and use its new command"
                        )
                    value = chosen_job(
                        *(args.source, args.output, preview, inputs["presets"]),
                        client_rules=rules,
                    )
                elif policies:
                    # Same job the desktop app builds: every candidate file, the chosen policies.
                    root = args.source.resolve()
                    files = [p.relative_to(root).as_posix() for p in candidates(root)]
                    value = selected_job(
                        *(args.source, args.output, args.preset, files, policies, exceptions),
                        client_rules=rules,
                    )
                else:
                    value = create_job(args.source, args.output, args.preset, exceptions)
                    if rules is not None:
                        clients.bind(value, rules)
                    value = resume_destination(value)
                resumed = discover_job(args.output) is not None
                if resumed and not args.json:
                    print(
                        "Resuming destination's saved job; immutable settings and selection retained"
                    )
                known = job_copies_lines(job_copies(value, args.records))
                save(args.config, value)
                for line in known:
                    print(line, file=sys.stderr)
                if args.json:
                    inspect = ["archivebench", "--json", "job", "inspect", str(args.config)]
                    inspect += [
                        part for item in args.records or [] for part in ("--records", str(item))
                    ]
                    created = {"job": str(args.config), "resumed": resumed}
                    created["warnings"] = ignored + known
                    if known:
                        created["untrusted_fields"] = ["warnings"]
                    emit({**created, "next": [shell_join(inspect)]})
                else:
                    print(args.config)
            else:
                execute = args.execute if args.operation == "run" else False
                plan = run_job(
                    args.config,
                    execute,
                    accept_uncertain_suitability=args.accept_uncertain_suitability,
                    size_limit=args.size_limit_bytes if args.operation == "run" else None,
                    records=args.records,
                )
                job_value = json.loads(args.config.read_text(encoding="utf-8"))
                report = plan_report(job_value, plan, args.files)
                if execute:
                    report["records"] = record_outcomes(Path(job_value["output_root"]), args.files)
                    report["untrusted_fields"] = ["records.failed[].error"]
                report["warnings"] = [*report.get("warnings", []), *ignored]
                if args.json:
                    emit(report)
                elif args.files:
                    emit(report["files"])
        elif args.command == "review":
            directory = args.results.resolve().parent
            if args.results.name != "results.json":
                raise ValueError("Choose canonical results.json")
            if args.operation == "inspect":
                value = (
                    inspect_review(directory, args.trial)
                    if args.trial
                    else saved_reviews(directory)
                )
            elif not args.trial:
                raise ValueError("Choose --trial from results.json")
            elif args.operation == "launch":
                value = launch_review(directory, args.trial, args.viewer, args.display_bits)
            elif args.operation == "prepare":
                value = prepare_review(directory, args.trial, args.seconds)
            else:
                value = record_review(
                    directory,
                    args.trial,
                    args.decision,
                    args.reviewer,
                    [float(item.strip()) for item in args.objections.split(",") if item.strip()],
                    args.note,
                    args.method,
                )
                write_report(json.loads(args.results.read_text(encoding="utf-8")), directory)
            emit(value)
        elif args.command == "preset":
            if args.operation == "list":
                emit(
                    [
                        {"path": str(path), **json.loads(path.read_text(encoding="utf-8"))}
                        for path in starter_paths()
                    ]
                )
                return
            if args.document is None:
                raise ValueError(
                    "Supply a preset document path; use preset list for built-in starters"
                )
            document = json.loads(args.document.read_text(encoding="utf-8"))
            settings = resolve_settings(document)
            if args.operation == "inspect":
                context = (
                    json.loads(args.context.read_text(encoding="utf-8")) if args.context else None
                )
                emit(inspect_preset(document, context))
            else:
                if args.output is None or args.output.exists():
                    raise ValueError("Choose a new --output path")
                value = (
                    document
                    if document.get("type") == "archive-preset"
                    else make_preset(settings, args.name, args.description)
                )
                save(args.output, value)
                if args.json:
                    emit({"preset": str(args.output), "name": value["name"]})
                else:
                    print(args.output)
        elif args.command == "setup":
            try:
                wizard(args.config, args.comparison, args.strategy)
            except EOFError:
                bench = "archivebench --json bench SOURCE --output RUN --depth scout"
                raise DetailedError(
                    "setup asks questions and got no input. Run it in a terminal, or compare "
                    f"without questions: {bench}",
                    cause="needs_terminal",
                    next_commands=[{"run": bench, "ready": False, "needs": ["SOURCE", "RUN"]}],
                ) from None
            if args.json:
                config = json.loads(args.config.read_text(encoding="utf-8"))
                command = ["archivebench", "--json", "benchmark", str(args.config)]
                emit(
                    {
                        "config": str(args.config),
                        "plan": experiment_plan(config),
                        "next": [shlex.join([*command, "--output", "runs/my-test"])],
                    }
                )
        elif args.command == "doctor":
            if args.config:
                config = json.loads(args.config.read_text(encoding="utf-8"))
                validate_config(config)
                value = availability(config, refresh=args.refresh)
            else:
                value = inventory()
                value["format_checks"] = [
                    check_capability(value, encoder, pixel)
                    for encoder in value["configured"]
                    for pixel in LAYOUTS
                ]
                value["note"] = (
                    "Hardware/FFmpeg limits exclude known unsupported formats. Remaining candidates need doctor --config CONFIG for bounded exact-format probes."
                )
            from .advisories import collect_advisories
            from .calibration import load_eye_profile
            from .scoring import detect_scoring_backends
            from .telemetry import snapshot_sensors

            value["telemetry"] = snapshot_sensors()
            value["scoring_backends"] = detect_scoring_backends()
            value["eye_profile"] = load_eye_profile()
            value["advisories"] = collect_advisories(telemetry=value["telemetry"])
            emit(value)
        elif args.command == "scan" and args.identify:
            from .recording_modes import identify, observe, read_gop

            require_sources([args.source])
            if not args.source.is_file() or args.limit is not None:
                raise ValueError("--identify reads one clip; give a file and leave out --limit")
            info = probe(args.source)
            video, gop = primary(info), None
            if args.gop_seconds is not None:
                rate = video.get("avg_frame_rate")
                gop = read_gop(args.source, video["index"], rate, args.gop_seconds)
            stated = {
                "camera": args.camera,
                "firmware": args.firmware,
                "recorder": args.recorder,
                "mode": args.stated_mode,
                "log_profile": args.log_profile,
            }
            emit(
                {
                    "file": str(args.source),
                    **identify(observe(info, gop), stated),
                    "untrusted_fields": ["observed"],
                }
            )
        elif args.command == "scan":
            only = ("camera", "firmware", "recorder", "stated_mode", "log_profile", "gop_seconds")
            if any(getattr(args, name) is not None for name in only):
                raise ValueError("Options that describe one clip need --identify")
            if not args.source.is_dir():
                print(
                    f"Warning: {args.source} is not a folder, so no clips are listed.",
                    file=sys.stderr,
                )
            clips = [str(path) for path in candidates(args.source.resolve())]
            if args.limit is None:
                emit(clips)
                if len(clips) > 200:
                    print(
                        f"Warning: {len(clips)} clips listed; --limit N caps it.", file=sys.stderr
                    )
            else:
                if args.limit < 1:
                    raise ValueError("--limit must be at least 1")
                every = ["archivebench", "--json", "scan", str(args.source)]
                every += ["--limit", str(len(clips))]
                cut = len(clips) > args.limit
                emit(
                    {
                        "clips": clips[: args.limit],
                        "count": len(clips),
                        "truncated": cut,
                        "next": [shlex.join(every)] if cut else [],
                    }
                )
        elif args.command == "reframe":
            from .reframe import reframe

            require_sources([args.source])
            presets = [json.loads(p.read_text(encoding="utf-8")) for p in args.preset or []]
            emit(
                reframe(
                    *(args.source, args.delivery, args.position, args.compare, args.keep),
                    presets=presets,
                    preview=args.preview,
                    at=args.at,
                )
            )
        elif args.command == "contents":
            require_sources([args.source])
            if os.name == "nt" and any('"' in word for word in sys.argv):
                raise ValueError(
                    "Write the note or device without a double quote: Windows PowerShell 5.1 "
                    "would drop it from the printed command and change your record"
                )
            contents = preview_contents(
                args.source,
                copy_gb=args.copy_gb,
                copy_of=args.copy_of,
                destination=args.destination,
                fit_reserve_bytes=args.fit_reserve_bytes,
                fit_floor=args.fit_floor,
                fit_delivery=args.fit_delivery,
                fit_position=args.fit_position,
                **choice_inputs(args),
            )
            steps = []
            if not args.files:
                steps.append(shell_join(["archivebench", *sys.argv[1:], "--files"]))
                contents = shorten(contents)
            if contents["choices"] and contents["options"] and contents["storage"]["copied_files"]:
                steps.append(job_command(args, contents["selection_id"]))
                contents["next_needs_values"] = ["JOB.json", "ARCHIVE"]
            if steps:
                contents["next"] = steps
            if args.json:
                emit(contents)
            else:
                print(contents_text(contents))
                if "next_needs_values" in contents:
                    print(
                        "\nNext: create the job with these choices. It encodes nothing and "
                        f"approves no deletion.\n  {steps[-1]}"
                    )
            if contents["status"] == "interrupted":
                raise KeyboardInterrupt
        elif args.command == "explain":
            emit(run_explain(args))
        elif args.command == "copies":
            require_sources([args.source, *(args.records or [])])
            found = find_copies(args.source, args.records)
            if args.json:
                emit(found)
            else:
                print(copies_text(found))
        elif args.command == "selections":
            from .selections import contents_words, preview_selections, selections_text

            require_sources([path for path in (args.source, args.marks, args.edit) if path])
            selected = preview_selections(args.source, marks=args.marks, edit=args.edit)
            if words := contents_words(selected):
                selected["next"] = [shell_join(words)]
                needs = [
                    name
                    for name in ("PRESET.json", "FEWER-PIXELS.json", "SELECTIONS.json")
                    if name in words
                ]
                if needs:
                    selected["next_needs_values"] = needs
            if args.json:
                emit(selected)
            else:
                print(selections_text(selected))
                if "SELECTIONS.json" in words:
                    print("\nThe list is long: first save the --json result as SELECTIONS.json.")
                if words:
                    print(f"\nNext: preview these choices.\n  {selected['next'][0]}")
        elif args.command == "benchmark":
            with recoverable(args.output), identified(args.output):
                result = benchmark(args.config, args.output)
            fixed = result["config"].get("strategy") == "fixed"
            page = args.output / "report.html" if fixed else write_report(result, args.output)
            outcome = {
                "status": result.get("status"),
                "comparison_limit_reached": result.get("comparison_limit_reached", False),
                "completed_trials": len(result.get("trials", [])),
                "validation_status": result.get("validation_status", "unavailable"),
                "note": "Completed processing is separate from quality qualification. Review missing/failed evidence before selecting a preset.",
            }
            if args.json:
                results = str(args.output / "results.json")
                emit(
                    {
                        **outcome,
                        "summary": comparison_summary(result),
                        **skipped_work(result),
                        "results": results,
                        "report": str(page),
                        "next": [
                            shlex.join(
                                [
                                    "archivebench",
                                    "--json",
                                    "review",
                                    "inspect",
                                    "--results",
                                    results,
                                ]
                            )
                        ],
                    }
                )
            else:
                print(comparison_summary(result))
                print(json.dumps(outcome))
                print(page)
        elif args.command == "report":
            page = write_report(
                json.loads(args.results.read_text(encoding="utf-8")), args.results.parent
            )
            if args.json:
                emit({"report": str(page), "results": str(args.results)})
            else:
                print(page)
        elif args.command == "archive":
            files = archive(args.source, args.output, args.settings, args.execute)
            if args.json:
                document = {
                    "executed": args.execute,
                    "file_count": len(files),
                    "files": [str(path) for path in files[:200]],
                    "files_truncated": len(files) > 200,
                    "warnings": [],
                    "next": [],
                }
                if args.execute:
                    document["records"] = record_outcomes(args.output)
                    document["untrusted_fields"] = ["records.failed[].error"]
                else:
                    document["warnings"] = [
                        "This list checks no file. `job create` then `job inspect` probes every "
                        "file before encoding."
                    ]
                emit(document)
        elif args.command == "cleanup":
            value = cleanup(args.output, args.execute, args.reviewed, preview_id=args.preview_id)
            warnings = []
            folder = ["--output", str(args.output)]
            if args.execute and args.preview_id is None:
                warnings.append(
                    "Deleted without --preview-id, so nothing tied this run to the list that was "
                    "approved. Pass the preview's preview_id next time."
                )
            for warning in warnings:
                print(f"Warning: {warning}", file=sys.stderr)
            if args.json:
                value["warnings"] = warnings
                value["next"] = []
                if value["acceptance_required"]:
                    value["next"] = [
                        shlex.join(["archivebench", "--json", "acceptance", "inspect", *folder])
                    ]
                elif not args.execute and value["files"]:
                    # Kept out of `next`: deletion needs a person's yes to this exact list.
                    flags = ["--execute", "--reviewed", "--preview-id", value["preview_id"]]
                    value["next_commands"] = [
                        {
                            "run": shlex.join(
                                ["archivebench", "--json", "cleanup", *folder, *flags]
                            ),
                            "ready": False,
                            "needs": ["the owner's approval of the listed files"],
                            "irreversible": True,
                        }
                    ]
                emit(value)
        elif args.command == "matrix":
            require_sources(args.sources)
            from .progressive import hardware_matrix

            value = hardware_matrix(args.sources, refresh=args.refresh, probe=args.probe)
            warnings: list[str] = []
            if value.get("has_422"):
                warnings.append(
                    "4:2:2 footage detected: some GPU/AV1 encoders cannot preserve 4:2:2. "
                    "Pass --lane 420-10-original to explicitly compare 10-bit 4:2:0."
                )
            if not args.show_all:
                keep_encoders = {
                    cell["encoder"]
                    for cell in value["cells"]
                    if cell["status"] in ("verified", "candidate")
                }
                filtered_out = len(value["encoders"]) - len(keep_encoders)
                value["encoders"] = [e for e in value["encoders"] if e["encoder"] in keep_encoders]
                value["cells"] = [c for c in value["cells"] if c["encoder"] in keep_encoders]
                value["filtered_out"] = filtered_out
            value["clip_count"] = len(value["clips"])
            value["clips_truncated"] = len(value["clips"]) > 20 and not args.show_all
            if value["clips_truncated"]:
                value["clips"] = value["clips"][:20]
                warnings.append(
                    "Only 20 clips are listed; every clip was checked. --all lists them."
                )
            value["warnings"] = warnings
            value["next"] = [
                shlex.join(
                    [
                        "archivebench",
                        "--json",
                        "bench",
                        *(str(p) for p in args.sources),
                        "--output",
                        "runs/scout",
                        "--depth",
                        "scout",
                    ]
                )
            ]
            emit(value)
        elif args.command == "scenes":
            require_sources(args.sources)
            from .progressive import suggest_scenes

            scenes = suggest_scenes(
                args.sources,
                count=args.count,
                sample_seconds=args.sample_seconds,
            )
            thumbnails_omitted = False
            if args.json and not args.thumbnails:
                scenes = [{k: v for k, v in s.items() if k != "thumbnail"} for s in scenes]
                thumbnails_omitted = True
            scan = scenes[0].get("scan") if scenes else None
            scenes = [{k: v for k, v in s.items() if k != "scan"} for s in scenes]
            payload = {
                "scenes": scenes,
                "scan": scan,
                "thumbnails_omitted": thumbnails_omitted,
                "next": [
                    shlex.join(
                        [
                            "archivebench",
                            "--json",
                            "bench",
                            *(str(p) for p in args.sources),
                            "--output",
                            "runs/scout",
                            "--depth",
                            "scout",
                        ]
                    )
                ],
            }
            emit(payload)
        elif args.command == "bench":
            from .discovery import configure, validate_search
            from .encoders import EFFORTS, SPECS
            from .progressive import (
                DEPTH_ORDER,
                DEPTHS,
                default_progressive_encoders,
                hardware_matrix,
                prior_suggestion,
                refine_progressive,
                run_progressive,
                suggest_scenes,
            )

            selected_encoders: list[str] = []
            goal = args.goal or ("check" if args.preset else None)
            validate_search(goal, args.search, args.min_improvement_pct)
            if args.prior_run and (not args.search or args.preset):
                raise ValueError("Use --prior-run with --search bayesian and without --preset")
            if not goal and any(
                v is not None for v in (args.floor, args.max_gib_hour, args.purpose)
            ):
                raise ValueError("Use --goal or --preset with --floor, --max-gib-hour or --purpose")
            if goal and (
                args.refine or args.depth not in (None, "thorough") or args.scoring == "fast"
            ):
                raise ValueError(
                    "A single goal uses Thorough scoring and cannot be combined with --refine or fast scoring"
                )
            if args.preset and (args.encoders or args.all_encoders or args.efforts or args.lanes):
                raise ValueError("A saved preset already selects the encoder, effort and format")
            if goal == "check" and not args.preset:
                raise ValueError("Supply --preset to check a saved preset")
            args.depth = args.depth or ("thorough" if goal else "quick")
            if args.scenes is not None and args.scenes < 1:
                raise ValueError("Supply a positive number of scenes")
            if args.refine:
                parts = args.refine.split(":")
                if len(parts) != 4:
                    raise ValueError("--refine expects variant:encoder:effort:quality")
                var_id, enc_name, eff_name, q_text = parts
                if enc_name not in SPECS:
                    raise BadArgument("encoder", enc_name, sorted(SPECS))
                if eff_name not in EFFORTS:
                    raise BadArgument("effort", eff_name, sorted(EFFORTS))
                saved_run = args.output / "results.json"
                if saved_run.is_file():
                    saved_config = json.loads(saved_run.read_text(encoding="utf-8"))["config"]
                    variant_ids = [v["id"] for v in format_variants(saved_config)]
                    if var_id not in variant_ids:
                        raise BadArgument("variant", var_id, variant_ids)
                value = refine_progressive(
                    args.output,
                    variant_id=var_id,
                    encoder=enc_name,
                    effort=eff_name,
                    quality=int(q_text),
                )
                selected_encoders = [enc_name]
            else:
                if not args.sources:
                    raise ValueError("Supply at least one source clip or folder")
                require_sources(args.sources)
                for name in args.encoders or []:
                    if name not in SPECS:
                        raise BadArgument("encoder", name, sorted(SPECS))
                lanes = {v["id"]: v for v in VARIANT_PRESETS}
                for lane_id in args.lanes or []:
                    if lane_id not in lanes:
                        raise BadArgument("lane id", lane_id, list(lanes))
                depth_cfg = DEPTHS[args.depth]
                scene_count = args.scenes or (int(depth_cfg["max_scenes"]) if goal else 1)
                existing_samples = []
                existing_results_path = args.output / "results.json"
                if existing_results_path.is_file():
                    try:
                        existing = json.loads(existing_results_path.read_text(encoding="utf-8"))
                    except OSError, ValueError:
                        existing = {}
                    if existing.get("strategy") == "progressive":
                        prior = list(existing.get("config", {}).get("samples", []))
                        resolved_sources = {p.resolve() for p in args.sources}
                        if (
                            len(prior) >= scene_count
                            and prior
                            and all(
                                Path(s["path"]).resolve() in resolved_sources
                                for s in prior[:scene_count]
                            )
                        ):
                            existing_samples = prior
                if existing_samples:
                    scenes = existing_samples
                else:
                    scenes = suggest_scenes(
                        args.sources,
                        count=scene_count,
                        reserve_validation=bool(goal),
                        sample_seconds=args.sample_seconds or depth_cfg["default_sample_seconds"],
                    )
                variants = [dict(lanes[lane_id]) for lane_id in args.lanes or ["match-source"]]
                if args.encoders:
                    selected_encoders = list(args.encoders)
                elif not args.all_encoders and not args.preset:
                    mx = hardware_matrix(args.sources, probe=False)
                    hw_full = inventory()
                    selected_encoders = default_progressive_encoders(hw_full, mx["clips"], variants)
                bench_config: dict[str, Any] = {
                    "version": 1,
                    "strategy": "progressive",
                    "depth": args.depth,
                    "scoring": args.scoring,
                    "budget_minutes": args.budget
                    if args.budget is not None
                    else depth_cfg["budget_minutes"],
                    "variants": variants,
                    "samples": [
                        {
                            "path": s["path"],
                            "label": s["label"],
                            "start": s["start"],
                            "seconds": s["seconds"],
                            **{
                                key: s[key]
                                for key in (
                                    "group",
                                    "reason",
                                    "selection_method",
                                    "untested_groups",
                                    "untested_sources",
                                )
                                if key in s
                            },
                        }
                        for s in scenes
                    ],
                }
                if selected_encoders:
                    bench_config["encoders"] = selected_encoders
                if args.efforts:
                    bench_config["efforts"] = args.efforts
                if goal:
                    configure(
                        bench_config,
                        goal=goal,
                        floor=args.floor if args.floor is not None else 93.0,
                        preset=json.loads(args.preset.read_text(encoding="utf-8"))
                        if args.preset
                        else None,
                        max_gib_hour=args.max_gib_hour,
                        search=args.search,
                        min_improvement_pct=args.min_improvement_pct,
                    )
                    selected_encoders = bench_config.get("encoders", [])
                    if args.purpose:
                        bench_config["purpose"] = args.purpose
                    if args.project_hours is not None:
                        if not args.search or not 0 < args.project_hours < 1e6:
                            raise ValueError("--project-hours needs --search and a positive number")
                        bench_config["project_footage_seconds"] = args.project_hours * 3600
                    if args.prior_run:
                        bench_config["prior_seed"] = prior_suggestion(args.prior_run, bench_config)
                footage = sum(float(s["seconds"]) for s in scenes)
                print(
                    f"Sections to encode for each setting: {len(scenes)} ({footage:g} s of footage)",
                    file=sys.stderr,
                )
                if not existing_samples and scenes and "scan" in scenes[0]:
                    scan = scenes[0]["scan"]
                    print(
                        f"Scan: {scan['seconds']:g} s, {len(scan['not_looked_at'])} windows "
                        f"not looked at (limit {scan['limit_seconds']:g} s), "
                        f"{len(scan['outliers'])} outliers; "
                        "`scenes` names them and what no section covers",
                        file=sys.stderr,
                    )
                for scene in scenes:
                    note = f": {scene['reason']}" if scene.get("reason") else ""
                    print(f"  {scene['label']} at {scene['start']:g} s{note}", file=sys.stderr)
                value = run_progressive(bench_config, args.output)
            if args.json:
                next_cmds = [
                    shlex.join(
                        [
                            "archivebench",
                            "--json",
                            "pack",
                            str((args.output / "results.json").resolve()),
                            "--save",
                            "presets",
                        ]
                    )
                ]
                if goal and value.get("discovery", {}).get("status") != "validated":
                    next_cmds = []
                cur_depth = args.depth if not args.refine and not goal else None
                if cur_depth in DEPTH_ORDER and DEPTH_ORDER.index(cur_depth) + 1 < len(DEPTH_ORDER):
                    next_depth = DEPTH_ORDER[DEPTH_ORDER.index(cur_depth) + 1]
                    upgrade = [
                        "archivebench",
                        "--json",
                        "bench",
                        *(str(p) for p in args.sources),
                        "--output",
                        str(args.output.resolve()),
                        "--depth",
                        next_depth,
                    ]
                    for flag, choices in (
                        ("--lane", args.lanes),
                        ("--encoder", args.encoders),
                        ("--effort", args.efforts),
                    ):
                        for choice in choices or []:
                            upgrade.extend([flag, choice])
                    if args.all_encoders:
                        upgrade.append("--all-encoders")
                    for key in ("sample_seconds", "scenes", "budget", "scoring"):
                        setting = getattr(args, key)
                        if setting is not None:
                            upgrade.extend(["--" + key.replace("_", "-"), str(setting)])
                    next_cmds.append(shlex.join(upgrade))
                pack_out, omitted = value.get("preset_pack"), {}
                if pack_out and not args.full:
                    # Both repeat what this document already holds.
                    pack_out = dict(pack_out)
                    if pack_out.pop("pareto_analysis", None):
                        omitted["preset_pack.pareto_analysis"] = "pareto_analysis"
                    if list(pack_out.get("variants", {}).values()) == [pack_out.get("slots")]:
                        pack_out.pop("variants")
                        omitted["preset_pack.variants"] = "preset_pack.slots"
                summary = {
                    "status": value.get("status", "completed"),
                    "results": str((args.output / "results.json").resolve()),
                    **skipped_work(value),
                    "output": str(args.output.resolve()),
                    "report": str((args.output / "report.html").resolve()),
                    "completed_trials": len(value.get("trials", value.get("added", []))),
                    "session_seconds": round(float(value.get("session_seconds", 0.0)), 2),
                    "selected_encoders": selected_encoders,
                    "session_timing": value.get("session_timing"),
                    "discovery": value.get("discovery"),
                    "validation_status": value.get("validation_status", "measured starting points"),
                    "scoring_backends": value.get("scoring_backends"),
                    "pareto_analysis": value.get("pareto_analysis")
                    or (value.get("preset_pack") or {}).get("pareto_analysis"),
                    "advisories": value.get("advisories", []),
                    "telemetry": value.get("telemetry"),
                    "warnings": value.get("warnings", []),
                    "preset_pack": pack_out,
                    "omitted": omitted,
                    "next": next_cmds,
                }
                emit(summary)
            else:
                print(
                    comparison_summary(value) if "trials" in value else json.dumps(value, indent=2)
                )
                if discovery := value.get("discovery"):
                    print(f"Single goal {goal} — {discovery['status']}")
                    if discovery.get("search_complete") is False:
                        print("Search incomplete. Results only cover settings tested so far.")
                    if discovery.get("search") == "bayesian":
                        print(
                            f"Bayesian search, minimum expected improvement {discovery['min_improvement_pct']:g}%"
                        )
                    for stop in discovery.get("stops", []):
                        print(
                            f"  {stop['encoder']} {stop['effort']} — {stop['reason']}, {stop['untested']} settings untested"
                        )
                        if advice := stop.get("worth"):
                            print(f"    {worth.describe(advice)}")
                    if winner := discovery.get("winner"):
                        print(
                            f"Tuning choice — {winner['encoder']} {winner['effort']} q{winner['quality']}"
                        )
                    if weakest := discovery.get("weakest"):
                        print(f"Weakest section — {weakest['sample']} at VMAF {weakest['vmaf']:g}")
                    for attempt in discovery["attempts"]:
                        scores = ", ".join(
                            f"{sid} {value:g}" for sid, value in attempt["scores"].items()
                        )
                        print(
                            f"  {attempt['encoder']} {attempt['effort']} q{attempt['quality']} — {attempt['status']} ({scores})"
                        )
                        if prediction := attempt.get("prediction"):
                            if goal == "smallest":
                                objective, cost = "bytes", optimization.size_text
                            else:
                                objective, cost = "encode_seconds", optimization.duration_text
                            estimate = prediction[objective]
                            actual = cost(attempt[objective]) if "vmaf" in attempt else "incomplete"
                            print(
                                f"    Expected {prediction['expected_improvement_pct']:.3g}% "
                                f"({prediction['expected_improvement_pct_per_second']:.3g}%/s), "
                                f"{cost(estimate['mean'])} ± {cost(estimate['sd'])} (measured {actual}), "
                                f"VMAF {prediction['vmaf']['mean']:.2f} ± {prediction['vmaf']['sd']:.2f}, "
                                f"evaluation {optimization.duration_text(prediction['evaluation_seconds']['mean'])} "
                                f"(measured {optimization.duration_text(attempt['evaluation_seconds'])})"
                            )
                            if advice := attempt.get("worth"):
                                print(f"    {worth.describe(advice)}")
                        elif attempt.get("reason"):
                            print(f"    Starting point or fallback — {attempt['reason']}")
                print(args.output / "report.html")
        elif args.command == "optimize":
            path = args.run / "results.json" if args.run.is_dir() else args.run
            data = json.loads(path.read_text(encoding="utf-8"))
            if (
                not isinstance(data, dict)
                or not isinstance(data.get("config"), dict)
                or not all(isinstance(data.get(k), list) for k in ("samples", "trials"))
            ):
                raise ValueError("Expected a benchmark run directory or results.json")
            values = (
                optimization.load_preferences(args.load_preferences)
                if args.load_preferences
                else {}
            )
            for key in (
                "quality_floor",
                "priority",
                "tolerance",
                "max_hours_per_hour",
                "min_saving_pct",
                "max_minutes_per_gib",
            ):
                if (setting := getattr(args, key)) is not None:
                    values[key] = setting
            try:
                analysis = optimization.analyze(data, **values)
            except (KeyError, TypeError, AttributeError, OverflowError) as error:
                raise ValueError("Invalid benchmark measurements or configuration") from error
            if args.save_preferences:
                optimization.save_preferences(args.save_preferences, analysis["preferences"])
            if args.json:
                emit(analysis)
            else:
                print(optimization.describe(analysis))
        elif args.command == "pack":
            from .progressive import build_preset_pack, saved_floor, save_pack_to_library

            data = json.loads(args.results.read_text(encoding="utf-8"))
            floor = args.quality_floor if args.quality_floor is not None else saved_floor(data)
            built = build_preset_pack(data, quality_floor=floor)
            warnings = []
            if args.save_dir:
                slot_list = (
                    [s.strip() for s in args.slots.split(",") if s.strip()] if args.slots else None
                )
                variants = built.get("variants", {})
                if args.variant and args.variant not in variants:
                    warnings.append(str(BadArgument("variant", args.variant, list(variants))))
                available = variants.get(args.variant) if args.variant else built.get("slots")
                slot_ids = [slot["id"] for slot in available or []]
                for slot_id in slot_list or []:
                    if slot_id not in slot_ids:
                        warnings.append(str(BadArgument("slot", slot_id, slot_ids)))
                saved = save_pack_to_library(
                    built,
                    args.save_dir,
                    slots=slot_list,
                    variant=args.variant,
                    overwrite=args.overwrite,
                )
                warnings += [
                    f"{item['requested_path']} holds other settings; saved as {item['path']}"
                    for item in saved
                    if "requested_path" in item
                ]
                if not saved:
                    warnings.append("No preset was saved.")
                next_cmds = []
                if saved:
                    next_cmds.append(
                        shlex.join(
                            [
                                "archivebench",
                                "--json",
                                "job",
                                "create",
                                "project.json",
                                "--source",
                                "SOURCE",
                                "--output",
                                "ARCHIVE",
                                "--preset",
                                saved[0]["path"],
                            ]
                        )
                    )
                document = {"saved": saved, "warnings": warnings, "next": next_cmds}
                if next_cmds:
                    # Placeholders in `next` that the caller fills in before running it.
                    document["next_needs_values"] = ["project.json", "SOURCE", "ARCHIVE"]
                emit(document)
            else:
                if args.slots or args.variant or args.overwrite:
                    warnings.append(
                        "--slots, --variant and --overwrite need --save; nothing saved."
                    )
                built_out = {
                    **built,
                    "warnings": [*built.get("warnings", []), *warnings],
                    "next": [
                        shlex.join(
                            [
                                "archivebench",
                                "--json",
                                "pack",
                                str(args.results.resolve()),
                                "--save",
                                "presets",
                            ]
                        )
                    ]
                    if built["slots"] and built.get("goal_qualified", True)
                    else [],
                }
                emit(built_out)
        elif args.command == "calibrate":
            from .calibration import (
                apply_quality_floor,
                clear_eye_profile,
                load_eye_profile,
                prepare_eye_calibration,
            )

            if args.operation == "profile":
                if args.clear:
                    cleared = clear_eye_profile()
                    emit({"cleared": cleared, "profile": None})
                else:
                    emit({"profile": load_eye_profile()})
            else:
                if args.results is None:
                    raise ValueError("Supply path to results.json")
                run_dir = args.results.resolve().parent
                if args.operation == "prepare":
                    emit(prepare_eye_calibration(run_dir))
                else:
                    floor = args.floor
                    res = apply_quality_floor(run_dir, floor, save_profile=args.save_profile)
                    warnings = []
                    if floor is not None and res["quality_floor"] != floor:
                        warnings.append(
                            f"--floor {floor:g} was applied as {res['quality_floor']:g} "
                            "(range 75-99, steps of 0.5)."
                        )
                    if floor is None and args.save_profile:
                        warnings.append("--save-profile needs --floor; no profile was saved.")
                    res["warnings"] = warnings
                    emit(res)
        elif args.command == "workspace":
            from .workspace import (
                init_workspace,
                record_archive_job,
                record_benchmark,
                sync_workspace,
                workspace_status,
            )

            if args.operation == "init":
                ws_out = init_workspace(args.folder, name=args.name)
            elif args.operation == "status":
                ws_out = workspace_status(args.folder)
            elif args.operation == "sync":
                ws_out = sync_workspace(args.folder)
            elif args.operation == "record-bench":
                if args.results is None:
                    raise ValueError("Supply --results path/to/results.json")
                ws_out = record_benchmark(
                    args.folder,
                    args.results,
                    camera=args.camera,
                    save_presets=not args.no_presets,
                )
            else:
                if args.job is None:
                    raise ValueError("Supply --job path/to/job.json")
                ws_out = record_archive_job(args.folder, args.job, shoot=args.shoot)
            emit(ws_out)
        elif args.command == "defects":
            from .defects import compare

            emit(
                compare(
                    args.source,
                    args.encode,
                    args.start,
                    args.seconds,
                    views=args.views,
                    save=args.save,
                )
            )
        elif args.command == "look":
            from .looks import check

            emit(
                check(
                    args.source,
                    args.encode,
                    args.start,
                    args.seconds,
                    args.lut,
                    args.lut_kind,
                    args.source_state,
                    args.transfer,
                    args.matrix,
                    args.range,
                    args.allow_double_transform,
                    views=args.views,
                    save=args.save,
                )
            )
        elif args.command == "ownership":
            from .ownership import calculate, format_text, load_assumptions

            result = calculate(load_assumptions(args.assumptions))
            if args.json:
                emit(result)
            else:
                print(format_text(result))
        elif args.command == "offload":
            from .offload import calculate, format_text, load

            result = calculate(load(args.numbers))
            if args.json:
                emit(result)
            else:
                print(format_text(result))
        elif args.command == "evidence":
            run_evidence(args, emit)
        elif args.command == "suggest":
            run_suggest(args, emit)
        elif args.command == "replay":
            from .replay import replay

            emit(replay(args.scope, goal=args.goal, floor=args.floor))
        elif args.command == "ui":
            from .ui import serve_ui

            serve_ui(
                host=args.host,
                port=args.port,
                preset_directory=args.preset_directory,
                initial_view=args.view,
                initial_paths=args.paths,
                initial_run=args.run_dir,
                open_browser=not args.no_browser,
                on_ready=(lambda url: emit({"url": url, "stop": "Ctrl+C or end this process"}))
                if args.json
                else None,
            )
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        if args.json:
            print(json.dumps(failure(error, sys.argv[1:])), file=sys.stderr)
            raise SystemExit(1) from error
        print(f"ArchiveBench: {error}", file=sys.stderr)
        if (
            sys.platform == "linux"
            and (report := failure(error, sys.argv[1:]))["reason"] == "folder_locked"
        ):
            print(report["hint"], file=sys.stderr)
        elif args.command == "benchmark":
            print(
                "Correct the reported problem, then rerun with the same configuration and output folder "
                "to reuse checked measurements. If source identities or encoding settings changed, "
                "choose a new output folder. Saved results.json can regenerate a report; "
                "interrupted trials restart from the beginning.",
                file=sys.stderr,
            )
        elif args.command in ("job", "archive"):
            print(
                "Correct the reported problem and repeat the original job/archive command without --execute to preflight again. "
                "Inspect archive-summary.html or archive-manifest.json if processing started; "
                "completed files are rechecked before reuse. A different job needs a new destination.",
                file=sys.stderr,
            )
        raise SystemExit(1) from error
    except KeyboardInterrupt:
        if args.json:
            print(json.dumps(failure(KeyboardInterrupt(), sys.argv[1:])), file=sys.stderr)
            raise SystemExit(130) from None
        recovery = (
            "Saved measurements remain in the output folder. Rerun benchmark with the same "
            "configuration and output folder; completed measurements are checked before reuse. "
            "Interrupted trials restart from the beginning. Use report on results.json to view saved evidence."
            if args.command == "benchmark"
            else "Inspect the saved archive manifest/summary and correct any failures. "
            "Rerun the same archive job; completed files are rechecked and unfinished files restart "
            "from the beginning. Any completed deletions remain permanent."
            if args.command in ("job", "archive", "cleanup", "acceptance")
            else "Inspect any saved output before retrying the same command."
        )
        print(
            "Stopped. " + recovery,
            file=sys.stderr,
        )
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
