#!/usr/bin/env python3
"""Sync generated rabbitcontrol-spec artifacts into downstream repos with SHA-256 lock verification."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import sys
import tempfile
from typing import Any

SPEC_ROOT = pathlib.Path(__file__).resolve().parent.parent
SPEC_REPO = "TokenBoom/rabbitcontrol-spec"

ARTIFACTS: dict[str, str] = {
    "rust-core": "dist/rust-core/error_catalog.rs",
    "rust-server": "dist/rust-server/error_codes.rs",
    "ts-web": "dist/ts-web/errorCatalog.ts",
    "kotlin-android": "dist/kotlin-android/RcErrorModels.kt",
    "swift-ios": "dist/swift-ios/RCErrorModels.swift",
}

DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_bytes(dest: pathlib.Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.tmp.", dir=str(dest.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_spec_version(spec_root: pathlib.Path) -> str:
    return (spec_root / "VERSION").read_text(encoding="utf-8").strip()


def validate_relative_target(
    raw_target: str, repo_root_resolved: pathlib.Path
) -> tuple[pathlib.Path, str]:
    """Validate that `raw_target` is a canonical relative POSIX file path inside `repo_root_resolved`."""
    if not isinstance(raw_target, str) or not raw_target:
        raise ValueError("target path must be a non-empty relative POSIX file path")
    if "\x00" in raw_target or "\\" in raw_target:
        raise ValueError(
            f"target path must use POSIX '/' separators without backslashes or NUL: {raw_target!r}"
        )
    if raw_target.startswith("/") or raw_target.endswith("/") or DRIVE_PREFIX_RE.match(raw_target):
        raise ValueError(f"target path must be a relative file path (not absolute/dir): {raw_target!r}")

    segments = raw_target.split("/")
    for seg in segments:
        if seg in ("", ".", ".."):
            raise ValueError(
                f"target path must not contain empty, '.', or '..' segments: {raw_target!r}"
            )
        if seg == ".git":
            raise ValueError(f"target path must not write inside '.git': {raw_target!r}")

    candidate = repo_root_resolved.joinpath(*segments)
    resolved = candidate.resolve()
    try:
        rel_resolved = resolved.relative_to(repo_root_resolved)
    except ValueError as exc:
        raise ValueError(
            f"target path {raw_target!r} escapes repo root {repo_root_resolved}"
        ) from exc

    if resolved == repo_root_resolved:
        raise ValueError(f"target path must refer to a file, not repo root: {raw_target!r}")
    if any(part == ".git" for part in rel_resolved.parts):
        raise ValueError(f"target path resolves inside '.git': {raw_target!r}")
    if resolved.exists() and resolved.is_dir():
        raise ValueError(f"target path points to an existing directory: {resolved}")

    return resolved, "/".join(segments)


def load_lock(lock_path: pathlib.Path) -> dict[str, Any]:
    if not lock_path.is_file():
        return {"spec_repo": SPEC_REPO, "spec_version": "", "files": []}
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise ValueError(f"invalid lock file format: {lock_path}")
    return data


def write_lock(lock_path: pathlib.Path, data: dict[str, Any]) -> None:
    data["files"] = sorted(data["files"], key=lambda item: item["target"])
    payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    atomic_write_bytes(lock_path, payload)


def sync_artifact(
    spec_root: pathlib.Path,
    artifact_key: str,
    repo_root: pathlib.Path,
    target_rel: str,
    lock_path: pathlib.Path,
) -> int:
    if artifact_key not in ARTIFACTS:
        print(
            f"ERROR: unknown artifact {artifact_key!r}. Choose one of: {sorted(ARTIFACTS)}",
            file=sys.stderr,
        )
        return 1

    rel_source = ARTIFACTS[artifact_key]
    source_path = (spec_root / rel_source).resolve()
    if not source_path.is_file():
        print(
            f"ERROR: generated artifact missing: {source_path}. Run codegen/generate.py first.",
            file=sys.stderr,
        )
        return 1

    repo_root_resolved = repo_root.resolve()
    if not repo_root_resolved.is_dir():
        print(f"ERROR: repo root directory does not exist: {repo_root_resolved}", file=sys.stderr)
        return 1

    try:
        target_path, normalized_rel = validate_relative_target(target_rel, repo_root_resolved)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    source_bytes = source_path.read_bytes()
    atomic_write_bytes(target_path, source_bytes)

    version = read_spec_version(spec_root)
    digest = hashlib.sha256(source_bytes).hexdigest()

    lock_data = load_lock(lock_path)
    lock_data["spec_repo"] = SPEC_REPO
    lock_data["spec_version"] = version

    new_record = {
        "artifact": artifact_key,
        "source": rel_source,
        "target": normalized_rel,
        "sha256": digest,
    }
    updated_files = [
        item for item in lock_data["files"] if item.get("target") != normalized_rel
    ]
    updated_files.append(new_record)
    lock_data["files"] = updated_files
    write_lock(lock_path, lock_data)

    print(
        f"Synced {artifact_key} (v{version}) -> {target_path}\n"
        f"Updated lock: {lock_path} (sha256={digest})"
    )
    return 0


def check_lock(
    spec_root: pathlib.Path,
    repo_root: pathlib.Path,
    lock_path: pathlib.Path,
    compare_dist: bool,
) -> int:
    if not lock_path.is_file():
        print(f"ERROR: lock file not found: {lock_path}", file=sys.stderr)
        return 1

    try:
        lock_data = load_lock(lock_path)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: failed to read lock file {lock_path}: {exc}", file=sys.stderr)
        return 1

    entries = lock_data.get("files", [])
    if not entries:
        print(f"ERROR: lock file contains no tracked files: {lock_path}", file=sys.stderr)
        return 1

    repo_root_resolved = repo_root.resolve()
    failures: list[str] = []

    lock_repo = lock_data.get("spec_repo")
    lock_version = lock_data.get("spec_version")
    if lock_repo != SPEC_REPO:
        failures.append(f"spec_repo mismatch: lock={lock_repo!r}, expected={SPEC_REPO!r}")
    if not isinstance(lock_version, str) or not lock_version.strip():
        failures.append(f"spec_version must be a non-empty string, got {lock_version!r}")

    if compare_dist:
        current_version = read_spec_version(spec_root)
        if lock_version != current_version:
            failures.append(
                f"spec_version mismatch against spec root: lock={lock_version!r}, spec={current_version!r}"
            )

    seen_targets: set[str] = set()
    for item in entries:
        if not isinstance(item, dict):
            failures.append(f"malformed lock entry (not an object): {item!r}")
            continue

        target_rel = item.get("target")
        expected_sha = item.get("sha256")
        artifact_key = item.get("artifact")
        source_rel = item.get("source")

        if not isinstance(target_rel, str) or not isinstance(expected_sha, str):
            failures.append(f"malformed lock entry: {item!r}")
            continue

        try:
            target_path, normalized_rel = validate_relative_target(target_rel, repo_root_resolved)
        except ValueError as exc:
            failures.append(f"invalid lock target {target_rel!r}: {exc}")
            continue

        if normalized_rel in seen_targets:
            failures.append(f"duplicate target entry in lock file: {normalized_rel!r}")
            continue
        seen_targets.add(normalized_rel)

        if not target_path.is_file():
            failures.append(f"missing synced file: {target_path}")
            continue

        actual_sha = sha256_file(target_path)
        if actual_sha != expected_sha:
            failures.append(
                f"SHA-256 mismatch for {target_rel} (hand-edited or stale):\n"
                f"  lock:   {expected_sha}\n"
                f"  actual: {actual_sha}"
            )

        if compare_dist:
            if artifact_key not in ARTIFACTS:
                failures.append(f"unknown artifact key in lock: {artifact_key!r}")
                continue
            expected_source = ARTIFACTS[artifact_key]
            if source_rel != expected_source:
                failures.append(
                    f"source mismatch for {target_rel}: lock={source_rel!r}, expected={expected_source!r}"
                )
            dist_path = (spec_root / expected_source).resolve()
            if not dist_path.is_file():
                failures.append(f"dist artifact missing: {dist_path}")
            else:
                dist_sha = sha256_file(dist_path)
                if dist_sha != actual_sha:
                    failures.append(
                        f"downstream file {target_rel} differs from current spec dist ({expected_source}):\n"
                        f"  dist:   {dist_sha}\n"
                        f"  actual: {actual_sha}"
                    )

    if failures:
        print("ERROR: spec-lock verification failed:\n- " + "\n- ".join(failures), file=sys.stderr)
        return 1

    print(
        f"OK: verified {len(entries)} synced artifact(s) against {lock_path} "
        f"(spec v{lock_version})."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync generated rabbitcontrol-spec artifacts into downstream repos and verify SHA-256 lock."
    )
    parser.add_argument(
        "--spec-root",
        type=pathlib.Path,
        default=SPEC_ROOT,
        help="Path to rabbitcontrol-spec root (default: repo root)",
    )
    parser.add_argument(
        "--repo",
        type=pathlib.Path,
        required=True,
        help="Path to target downstream repository root",
    )
    parser.add_argument(
        "--lock-file",
        type=pathlib.Path,
        default=None,
        help="Path to spec-lock.json (default: <repo>/spec-lock.json)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify synced files in --repo match spec-lock.json SHA-256 checksums.",
    )
    parser.add_argument(
        "--compare-dist",
        action="store_true",
        help="With --check, also assert target files and metadata match current dist/ in --spec-root.",
    )
    parser.add_argument(
        "--artifact",
        choices=sorted(ARTIFACTS.keys()),
        help="Artifact key to sync (required unless --check is specified).",
    )
    parser.add_argument(
        "--target",
        help="Relative POSIX destination file path inside --repo (required unless --check is specified).",
    )
    args = parser.parse_args(argv)

    spec_root = args.spec_root.resolve()
    repo_root = args.repo.resolve()
    lock_path = (args.lock_file or (repo_root / "spec-lock.json")).resolve()

    if args.check:
        return check_lock(spec_root, repo_root, lock_path, compare_dist=args.compare_dist)

    if not args.artifact or not args.target:
        parser.error("--artifact and --target are required when --check is not set")

    return sync_artifact(spec_root, args.artifact, repo_root, args.target, lock_path)


if __name__ == "__main__":
    raise SystemExit(main())
