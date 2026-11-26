#!/usr/bin/env python3
"""Zero-dependency multi-language error contract code generator for TokenBoom/rabbitcontrol-spec."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import pathlib
import re
import sys
import tempfile
from typing import Any

SPEC_ROOT = pathlib.Path(__file__).resolve().parent.parent

VALID_DOMAINS = {
    "auth",
    "account",
    "device",
    "pki",
    "signal",
    "relay",
    "session",
    "network",
    "proxy",
    "tool",
    "codec",
    "wol",
    "platform",
    "validation",
    "service",
    "server",
    "common",
}
VALID_SEVERITIES = ("info", "warning", "error", "critical")
VALID_PRESENTATIONS = ("inline", "toast", "banner", "modal")
VALID_ACTIONS = (
    "none",
    "retry",
    "relogin",
    "change_password",
    "open_settings",
    "open_permissions",
    "contact_admin",
)
VALID_OVERRIDE_PLATFORMS = ("macos", "windows", "linux", "android", "ios", "web")

CODE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
ALIAS_RE = re.compile(r"^[a-z][a-z0-9_]*$")
PARAM_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def to_upper_snake(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").upper()


def to_lower_camel(value: str) -> str:
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", value) if p]
    if not parts:
        return ""
    return parts[0].lower() + "".join(p.capitalize() for p in parts[1:])


def to_pascal(value: str) -> str:
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", value) if p]
    return "".join(p.capitalize() for p in parts)


def rust_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def ts_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f"'{escaped}'"


def kt_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def swift_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def find_template_placeholders(text: str) -> tuple[list[str], bool]:
    """Return (placeholder_names, has_malformed_braces)."""
    names: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "{":
            end = text.find("}", i + 1)
            if end == -1:
                return names, True
            inner = text[i + 1 : end]
            if not inner or "{" in inner:
                return names, True
            names.append(inner)
            i = end + 1
        elif ch == "}":
            return names, True
        else:
            i += 1
    return names, False


def check_placeholders(
    code: str, field_label: str, text: str, param_set: set[str], errors: list[str]
) -> None:
    placeholders, malformed = find_template_placeholders(text)
    if malformed:
        errors.append(f"{code}: {field_label} contains malformed template braces")
    for ph in placeholders:
        if ph not in param_set:
            errors.append(
                f"{code}: {field_label} references undeclared placeholder '{{{ph}}}' "
                f"(declared params: {sorted(param_set)})"
            )


def load_and_validate(spec_root: pathlib.Path) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    version_path = spec_root / "VERSION"
    catalog_path = spec_root / "errors" / "catalog.json"
    zh_path = spec_root / "errors" / "i18n" / "zh-CN.json"
    schema_path = spec_root / "errors" / "schema.json"

    for required in (version_path, catalog_path, zh_path, schema_path):
        if not required.is_file():
            raise ValueError(f"missing required contract file: {required}")

    version = version_path.read_text(encoding="utf-8").strip()
    if not SEMVER_RE.match(version):
        raise ValueError(f"VERSION must be semantic version X.Y.Z, got {version!r}")

    # Validate schema.json is valid JSON.
    json.loads(schema_path.read_text(encoding="utf-8"))

    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    zh_doc = json.loads(zh_path.read_text(encoding="utf-8"))

    errors: list[str] = []

    if catalog.get("version") != version:
        errors.append(
            f"catalog.json version ({catalog.get('version')!r}) != VERSION ({version!r})"
        )
    if zh_doc.get("version") != version:
        errors.append(
            f"i18n/zh-CN.json version ({zh_doc.get('version')!r}) != VERSION ({version!r})"
        )
    if zh_doc.get("locale") != "zh-CN":
        errors.append(f"i18n/zh-CN.json locale must be 'zh-CN', got {zh_doc.get('locale')!r}")

    raw_entries = catalog.get("errors")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("catalog.json 'errors' must be a non-empty list")

    zh_entries = zh_doc.get("entries")
    if not isinstance(zh_entries, dict):
        raise ValueError("i18n/zh-CN.json 'entries' must be an object")

    seen_codes: set[str] = set()
    seen_aliases: dict[str, str] = {}
    required_fields = {
        "code",
        "domain",
        "wire_aliases",
        "severity",
        "presentation",
        "action",
        "retryable",
        "params",
    }

    for idx, entry in enumerate(raw_entries):
        if not isinstance(entry, dict):
            errors.append(f"catalog.errors[{idx}] must be an object")
            continue

        missing = required_fields - set(entry.keys())
        extra = set(entry.keys()) - required_fields
        if missing:
            errors.append(f"catalog.errors[{idx}] missing fields: {sorted(missing)}")
            continue
        if extra:
            errors.append(f"catalog.errors[{idx}] unexpected fields: {sorted(extra)}")

        code = entry["code"]
        if not isinstance(code, str) or not CODE_RE.match(code):
            errors.append(f"catalog.errors[{idx}] invalid code: {code!r}")
            continue
        if code in seen_codes:
            errors.append(f"duplicate canonical error code: {code!r}")
        seen_codes.add(code)

        domain = entry["domain"]
        if domain not in VALID_DOMAINS:
            errors.append(f"{code}: invalid domain {domain!r}")
        elif not code.startswith(f"{domain}."):
            errors.append(f"{code}: code must start with '{domain}.'")

        if entry["severity"] not in VALID_SEVERITIES:
            errors.append(f"{code}: invalid severity {entry['severity']!r}")
        if entry["presentation"] not in VALID_PRESENTATIONS:
            errors.append(f"{code}: invalid presentation {entry['presentation']!r}")
        if entry["action"] not in VALID_ACTIONS:
            errors.append(f"{code}: invalid action {entry['action']!r}")
        if not isinstance(entry["retryable"], bool):
            errors.append(f"{code}: retryable must be boolean")

        aliases = entry["wire_aliases"]
        if not isinstance(aliases, list):
            errors.append(f"{code}: wire_aliases must be a list")
        else:
            local_aliases: set[str] = set()
            for alias in aliases:
                if not isinstance(alias, str) or not ALIAS_RE.match(alias):
                    errors.append(f"{code}: invalid wire_alias {alias!r}")
                    continue
                if alias in local_aliases:
                    errors.append(f"{code}: duplicate wire_alias {alias!r} within entry")
                local_aliases.add(alias)
                norm = alias.lower()
                if norm in seen_aliases:
                    errors.append(
                        f"conflicting wire_alias {alias!r}: used by both "
                        f"{seen_aliases[norm]!r} and {code!r}"
                    )
                else:
                    seen_aliases[norm] = code

        params = entry["params"]
        if not isinstance(params, list):
            errors.append(f"{code}: params must be a list")
            param_set: set[str] = set()
        else:
            param_set = set()
            for p in params:
                if not isinstance(p, str) or not PARAM_RE.match(p):
                    errors.append(f"{code}: invalid param name {p!r}")
                elif p in param_set:
                    errors.append(f"{code}: duplicate param {p!r}")
                else:
                    param_set.add(p)

        # Validate corresponding zh-CN entry
        copy = zh_entries.get(code)
        if not isinstance(copy, dict):
            errors.append(f"{code}: missing zh-CN i18n entry")
            continue

        allowed_copy_keys = {"title", "message", "suggestion", "platform_overrides"}
        extra_copy_keys = set(copy.keys()) - allowed_copy_keys
        if extra_copy_keys:
            errors.append(f"{code}: unexpected zh-CN keys {sorted(extra_copy_keys)}")

        for field in ("title", "message", "suggestion"):
            val = copy.get(field)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{code}: zh-CN '{field}' must be a non-empty string")
                continue
            check_placeholders(code, f"zh-CN '{field}'", val, param_set, errors)

        overrides = copy.get("platform_overrides", {})
        if overrides is not None:
            if not isinstance(overrides, dict):
                errors.append(f"{code}: platform_overrides must be an object")
            else:
                for plat, ov in overrides.items():
                    if plat not in VALID_OVERRIDE_PLATFORMS:
                        errors.append(f"{code}: unsupported platform_override {plat!r}")
                        continue
                    if not isinstance(ov, dict) or not ov:
                        errors.append(
                            f"{code}: platform_overrides.{plat} must be a non-empty object"
                        )
                        continue
                    for ov_k, ov_v in ov.items():
                        if ov_k not in ("title", "message", "suggestion"):
                            errors.append(
                                f"{code}: invalid key {ov_k!r} in platform_overrides.{plat}"
                            )
                            continue
                        if not isinstance(ov_v, str) or not ov_v.strip():
                            errors.append(
                                f"{code}: platform_overrides.{plat}.{ov_k} must be non-empty string"
                            )
                            continue
                        check_placeholders(
                            code, f"platform_overrides.{plat}.{ov_k}", ov_v, param_set, errors
                        )

    # Check wire aliases don't collide with canonical codes (defensive)
    for alias_norm, owner in seen_aliases.items():
        if alias_norm in seen_codes and alias_norm != owner:
            errors.append(f"wire_alias {alias_norm!r} collides with canonical code")

    # Check no orphan zh-CN entries
    orphan_zh = sorted(set(zh_entries.keys()) - seen_codes)
    if orphan_zh:
        errors.append(f"orphan zh-CN entries not present in catalog.json: {orphan_zh}")

    if errors:
        raise ValueError("Error contract validation failed:\n  - " + "\n  - ".join(errors))

    return version, raw_entries, zh_entries


def format_rust_str_slice(items: list[str], indent: str) -> str:
    if not items:
        return "&[]"
    inline = "&[" + ", ".join(rust_str(x) for x in items) + "]"
    # Keep within rustfmt 100-col limit taking field prefix (~24 chars) into account.
    if len(indent) + 22 + len(inline) <= 98:
        return inline
    inner_indent = indent + "    "
    lines = ["&["]
    for item in items:
        lines.append(f"{inner_indent}{rust_str(item)},")
    lines.append(f"{indent}]")
    return "\n".join(lines)


def generate_rust_core(
    version: str, entries: list[dict[str, Any]], zh_entries: dict[str, Any]
) -> str:
    lines: list[str] = [
        f"// @generated by TokenBoom/rabbitcontrol-spec v{version} — DO NOT EDIT",
        "",
        "//! Canonical RabbitControl error catalog, wire-alias resolver, and localized zh-CN copy.",
        "//!",
        f"//! Generated from `TokenBoom/rabbitcontrol-spec` v{version}.",
        "",
        "#![deny(unsafe_code)]",
        "#![deny(missing_docs)]",
        "",
        "use serde::{Deserialize, Serialize};",
        "",
        "/// Semantic version of the error contract specification.",
        f"pub const SPEC_VERSION: &str = {rust_str(version)};",
        "",
        "/// Target client/runtime platform used to resolve platform-specific error copy.",
        "#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]",
        '#[serde(rename_all = "snake_case")]',
        "pub enum ErrorPlatform {",
        "    /// Apple macOS desktop client or host service.",
        "    Macos,",
        "    /// Microsoft Windows desktop client or host service.",
        "    Windows,",
        "    /// Linux desktop or headless client/host.",
        "    Linux,",
        "    /// Android mobile client or host.",
        "    Android,",
        "    /// Apple iOS / iPadOS mobile client.",
        "    Ios,",
        "    /// Web administration console.",
        "    Web,",
        "    /// Platform-neutral fallback copy.",
        "    #[serde(other)]",
        "    Generic,",
        "}",
        "",
        "impl ErrorPlatform {",
        "    /// Returns the canonical `snake_case` identifier for this platform.",
        "    pub const fn as_str(self) -> &'static str {",
        "        match self {",
        '            Self::Macos => "macos",',
        '            Self::Windows => "windows",',
        '            Self::Linux => "linux",',
        '            Self::Android => "android",',
        '            Self::Ios => "ios",',
        '            Self::Web => "web",',
        '            Self::Generic => "generic",',
        "        }",
        "    }",
        "}",
        "",
        "/// Severity tier of a canonical error.",
        "#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]",
        '#[serde(rename_all = "snake_case")]',
        "pub enum ErrorSeverity {",
        "    /// Informational notice (non-failure state transition).",
        "    Info,",
        "    /// Recoverable warning or policy restriction.",
        "    Warning,",
        "    /// Critical security, account, or system failure requiring immediate action.",
        "    Critical,",
        "    /// Standard operation failure (also the fallback for unknown future values).",
        "    #[serde(other)]",
        "    Error,",
        "}",
        "",
        "impl ErrorSeverity {",
        "    /// Returns the canonical `snake_case` identifier for this severity.",
        "    pub const fn as_str(self) -> &'static str {",
        "        match self {",
        '            Self::Info => "info",',
        '            Self::Warning => "warning",',
        '            Self::Critical => "critical",',
        '            Self::Error => "error",',
        "        }",
        "    }",
        "}",
        "",
        "/// Recommended UI surface for rendering an error.",
        "#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]",
        '#[serde(rename_all = "snake_case")]',
        "pub enum ErrorPresentation {",
        "    /// Inline form or field validation message.",
        "    Inline,",
        "    /// Persistent top/section banner.",
        "    Banner,",
        "    /// Blocking modal dialog requiring explicit acknowledgment.",
        "    Modal,",
        "    /// Transient toast notification (also the fallback for unknown future values).",
        "    #[serde(other)]",
        "    Toast,",
        "}",
        "",
        "impl ErrorPresentation {",
        "    /// Returns the canonical `snake_case` identifier for this presentation mode.",
        "    pub const fn as_str(self) -> &'static str {",
        "        match self {",
        '            Self::Inline => "inline",',
        '            Self::Banner => "banner",',
        '            Self::Modal => "modal",',
        '            Self::Toast => "toast",',
        "        }",
        "    }",
        "}",
        "",
        "/// Primary recovery action suggested to the user interface.",
        "#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]",
        '#[serde(rename_all = "snake_case")]',
        "pub enum ErrorAction {",
        "    /// Retry the failed operation.",
        "    Retry,",
        "    /// Prompt the user to sign in again.",
        "    Relogin,",
        "    /// Navigate to mandatory password change flow.",
        "    ChangePassword,",
        "    /// Open application or server settings.",
        "    OpenSettings,",
        "    /// Open operating-system privacy or permission settings.",
        "    OpenPermissions,",
        "    /// Direct the user to contact the server administrator.",
        "    ContactAdmin,",
        "    /// No dedicated CTA button required (also the fallback for unknown future values).",
        "    #[serde(other)]",
        "    None,",
        "}",
        "",
        "impl ErrorAction {",
        "    /// Returns the canonical `snake_case` identifier for this action.",
        "    pub const fn as_str(self) -> &'static str {",
        "        match self {",
        '            Self::Retry => "retry",',
        '            Self::Relogin => "relogin",',
        '            Self::ChangePassword => "change_password",',
        '            Self::OpenSettings => "open_settings",',
        '            Self::OpenPermissions => "open_permissions",',
        '            Self::ContactAdmin => "contact_admin",',
        '            Self::None => "none",',
        "        }",
        "    }",
        "}",
        "",
        "/// Localized user-facing copy triple.",
        "#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize)]",
        "pub struct ErrorCopy {",
        "    /// Short human-readable title.",
        "    pub title: &'static str,",
        "    /// Detailed explanation message (may contain `{param}` placeholders).",
        "    pub message: &'static str,",
        "    /// Actionable recovery suggestion (may contain `{param}` placeholders).",
        "    pub suggestion: &'static str,",
        "}",
        "",
        "/// Per-platform partial override for localized copy.",
        "#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]",
        "pub struct ErrorPlatformCopyOverride {",
        "    /// Target platform to which this override applies.",
        "    pub platform: ErrorPlatform,",
        "    /// Optional override for `title`.",
        "    pub title: Option<&'static str>,",
        "    /// Optional override for `message`.",
        "    pub message: Option<&'static str>,",
        "    /// Optional override for `suggestion`.",
        "    pub suggestion: Option<&'static str>,",
        "}",
        "",
        "/// Static metadata and default localized copy for a single canonical error code.",
        "#[derive(Debug, Clone, Copy, PartialEq, Eq)]",
        "pub struct ErrorCatalogEntry {",
        "    /// Canonical dot-separated error code (e.g. `auth.invalid_credentials`).",
        "    pub code: &'static str,",
        "    /// Logical error domain (e.g. `auth`, `signal`, `platform`).",
        "    pub domain: &'static str,",
        "    /// Legacy or wire-protocol `snake_case` aliases mapped to this entry.",
        "    pub wire_aliases: &'static [&'static str],",
        "    /// Error severity tier.",
        "    pub severity: ErrorSeverity,",
        "    /// Recommended UI presentation surface.",
        "    pub presentation: ErrorPresentation,",
        "    /// Suggested primary recovery action.",
        "    pub action: ErrorAction,",
        "    /// Whether automatically or manually retrying the operation may succeed.",
        "    pub retryable: bool,",
        "    /// Declared `{param}` template parameter names.",
        "    pub params: &'static [&'static str],",
        "    /// Default Simplified Chinese (`zh-CN`) copy.",
        "    pub default_zh_cn: ErrorCopy,",
        "    /// Platform-specific `zh-CN` copy overrides.",
        "    pub zh_cn_overrides: &'static [ErrorPlatformCopyOverride],",
        "}",
        "",
        "/// Canonical error code string constants.",
        "pub mod codes {",
    ]

    for entry in entries:
        code = entry["code"]
        const_name = to_upper_snake(code)
        lines.append(f"    /// Canonical error code `{code}`.")
        const_line = f"    pub const {const_name}: &str = {rust_str(code)};"
        if len(const_line) <= 100:
            lines.append(const_line)
        else:
            lines.append(f"    pub const {const_name}: &str =")
            lines.append(f"        {rust_str(code)};")

    lines.append("}")
    lines.append("")
    lines.append("/// Complete static catalog of all canonical RabbitControl errors.")
    lines.append("pub const ERROR_CATALOG: &[ErrorCatalogEntry] = &[")

    for entry in entries:
        code = entry["code"]
        copy = zh_entries[code]
        sev = to_pascal(entry["severity"])
        pres = to_pascal(entry["presentation"])
        act = to_pascal(entry["action"])
        retryable = "true" if entry["retryable"] else "false"
        aliases_expr = format_rust_str_slice(entry["wire_aliases"], "        ")
        params_expr = format_rust_str_slice(entry["params"], "        ")
        overrides = copy.get("platform_overrides") or {}

        lines.append("    ErrorCatalogEntry {")
        lines.append(f"        code: {rust_str(code)},")
        lines.append(f"        domain: {rust_str(entry['domain'])},")
        lines.append(f"        wire_aliases: {aliases_expr},")
        lines.append(f"        severity: ErrorSeverity::{sev},")
        lines.append(f"        presentation: ErrorPresentation::{pres},")
        lines.append(f"        action: ErrorAction::{act},")
        lines.append(f"        retryable: {retryable},")
        lines.append(f"        params: {params_expr},")
        lines.append("        default_zh_cn: ErrorCopy {")
        lines.append(f"            title: {rust_str(copy['title'])},")
        lines.append(f"            message: {rust_str(copy['message'])},")
        lines.append(f"            suggestion: {rust_str(copy['suggestion'])},")
        lines.append("        },")
        if not overrides:
            lines.append("        zh_cn_overrides: &[],")
        else:
            lines.append("        zh_cn_overrides: &[")
            for plat in VALID_OVERRIDE_PLATFORMS:
                if plat not in overrides:
                    continue
                ov = overrides[plat]
                lines.append("            ErrorPlatformCopyOverride {")
                lines.append(f"                platform: ErrorPlatform::{to_pascal(plat)},")
                for f in ("title", "message", "suggestion"):
                    if f in ov:
                        lines.append(f"                {f}: Some({rust_str(ov[f])}),")
                    else:
                        lines.append(f"                {f}: None,")
                lines.append("            },")
            lines.append("        ],")
        lines.append("    },")

    lines.extend(
        [
            "];",
            "",
            "/// Looks up a catalog entry by its canonical dot-separated `code`.",
            "pub fn lookup_error_entry(code: &str) -> Option<&'static ErrorCatalogEntry> {",
            "    let trimmed = code.trim();",
            "    ERROR_CATALOG.iter().find(|entry| entry.code == trimmed)",
            "}",
            "",
            "/// Resolves a legacy/wire-protocol error code (or canonical code) to its canonical error code.",
            "///",
            "/// Matching is ASCII case-insensitive after trimming surrounding whitespace.",
            "pub fn resolve_wire_alias(wire_code: &str) -> Option<&'static str> {",
            "    let trimmed = wire_code.trim();",
            "    if trimmed.is_empty() {",
            "        return None;",
            "    }",
            "    for entry in ERROR_CATALOG {",
            "        if entry.code.eq_ignore_ascii_case(trimmed)",
            "            || entry",
            "                .wire_aliases",
            "                .iter()",
            "                .any(|alias| alias.eq_ignore_ascii_case(trimmed))",
            "        {",
            "            return Some(entry.code);",
            "        }",
            "    }",
            "    None",
            "}",
            "",
            "/// Resolves the localized Simplified Chinese (`zh-CN`) copy for `code` (or a wire alias)",
            "/// with optional platform-specific overrides applied.",
            "pub fn resolve_zh_cn_copy(code: &str, platform: ErrorPlatform) -> Option<ErrorCopy> {",
            "    let entry = lookup_error_entry(code)",
            "        .or_else(|| resolve_wire_alias(code).and_then(lookup_error_entry))?;",
            "    let mut copy = entry.default_zh_cn;",
            "    if platform != ErrorPlatform::Generic {",
            "        if let Some(ov) = entry",
            "            .zh_cn_overrides",
            "            .iter()",
            "            .find(|ov| ov.platform == platform)",
            "        {",
            "            if let Some(title) = ov.title {",
            "                copy.title = title;",
            "            }",
            "            if let Some(message) = ov.message {",
            "                copy.message = message;",
            "            }",
            "            if let Some(suggestion) = ov.suggestion {",
            "                copy.suggestion = suggestion;",
            "            }",
            "        }",
            "    }",
            "    Some(copy)",
            "}",
            "",
            "/// Renders `{param}` placeholders in a copy template using a single-pass scan over `template`.",
            "///",
            "/// Replacement values are written directly to the output buffer and are never re-scanned,",
            "/// preventing secondary placeholder expansion when a parameter value contains `{other}`.",
            "pub fn render_copy_template(template: &str, params: &[(&str, &str)]) -> String {",
            "    if params.is_empty() || !template.contains('{') {",
            "        return template.to_string();",
            "    }",
            "    let mut out = String::with_capacity(template.len());",
            "    let mut rest = template;",
            "    while let Some(open_idx) = rest.find('{') {",
            "        out.push_str(&rest[..open_idx]);",
            "        let after_open = &rest[open_idx + 1..];",
            "        let Some(close_idx) = after_open.find('}') else {",
            "            out.push_str(&rest[open_idx..]);",
            "            return out;",
            "        };",
            "        let key = &after_open[..close_idx];",
            "        if let Some(nested_open) = key.find('{') {",
            "            out.push('{');",
            "            out.push_str(&key[..nested_open]);",
            "            rest = &after_open[nested_open..];",
            "            continue;",
            "        }",
            "        if let Some((_, value)) = params.iter().find(|(k, _)| *k == key) {",
            "            out.push_str(value);",
            "        } else {",
            "            out.push('{');",
            "            out.push_str(key);",
            "            out.push('}');",
            "        }",
            "        rest = &after_open[close_idx + 1..];",
            "    }",
            "    out.push_str(rest);",
            "    out",
            "}",
            "",
        ]
    )
    return "\n".join(lines)


def generate_rust_server(version: str, entries: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        f"// @generated by TokenBoom/rabbitcontrol-spec v{version} — DO NOT EDIT",
        "",
        "//! Standalone RabbitControl server error code and wire-alias constants.",
        "//!",
        "//! Zero external crate dependencies; safe for direct inclusion in `rabbitcontrol-server`.",
        "",
        "#![deny(unsafe_code)]",
        "#![deny(missing_docs)]",
        "",
        "/// Semantic version of the error contract specification.",
        f"pub const SPEC_VERSION: &str = {rust_str(version)};",
        "",
        "/// Canonical dot-separated error code constants.",
        "pub mod canonical {",
    ]

    for entry in entries:
        code = entry["code"]
        const_name = to_upper_snake(code)
        lines.append(f"    /// Canonical error code `{code}`.")
        const_line = f"    pub const {const_name}: &str = {rust_str(code)};"
        if len(const_line) <= 100:
            lines.append(const_line)
        else:
            lines.append(f"    pub const {const_name}: &str =")
            lines.append(f"        {rust_str(code)};")

    lines.append("}")
    lines.append("")
    lines.append("/// Legacy and wire-protocol `snake_case` error code constants.")
    lines.append("pub mod wire {")

    alias_pairs: list[tuple[str, str]] = []
    for entry in entries:
        code = entry["code"]
        for alias in entry["wire_aliases"]:
            alias_pairs.append((alias, code))

    for alias, code in alias_pairs:
        const_name = to_upper_snake(alias)
        lines.append(f"    /// Wire alias `{alias}` (canonical: `{code}`).")
        const_line = f"    pub const {const_name}: &str = {rust_str(alias)};"
        if len(const_line) <= 100:
            lines.append(const_line)
        else:
            lines.append(f"    pub const {const_name}: &str =")
            lines.append(f"        {rust_str(alias)};")

    lines.append("}")
    lines.append("")
    lines.append("/// All canonical dot-separated error codes defined in this contract.")
    lines.append("pub const ALL_CANONICAL_CODES: &[&str] = &[")
    for entry in entries:
        lines.append(f"    {rust_str(entry['code'])},")
    lines.append("];")
    lines.append("")
    lines.append("/// Complete `(wire_alias, canonical_code)` mapping table.")
    lines.append("pub const WIRE_ALIAS_MAP: &[(&str, &str)] = &[")
    for alias, code in alias_pairs:
        inner = f"{rust_str(alias)}, {rust_str(code)}"
        if len(inner) <= 60:
            lines.append(f"    ({inner}),")
        else:
            lines.append("    (")
            lines.append(f"        {rust_str(alias)},")
            lines.append(f"        {rust_str(code)},")
            lines.append("    ),")
    lines.extend(
        [
            "];",
            "",
            "/// Resolves a wire error code (or canonical code) to its canonical dot-separated code.",
            "pub fn canonical_for_wire(wire_code: &str) -> Option<&'static str> {",
            "    let trimmed = wire_code.trim();",
            "    if trimmed.is_empty() {",
            "        return None;",
            "    }",
            "    for &canonical in ALL_CANONICAL_CODES {",
            "        if canonical.eq_ignore_ascii_case(trimmed) {",
            "            return Some(canonical);",
            "        }",
            "    }",
            "    for &(alias, canonical) in WIRE_ALIAS_MAP {",
            "        if alias.eq_ignore_ascii_case(trimmed) {",
            "            return Some(canonical);",
            "        }",
            "    }",
            "    None",
            "}",
            "",
            "/// Returns the primary wire-protocol alias for a canonical error code, if defined.",
            "pub fn primary_wire_alias(canonical_code: &str) -> Option<&'static str> {",
            "    let trimmed = canonical_code.trim();",
            "    WIRE_ALIAS_MAP",
            "        .iter()",
            "        .find(|&&(_, canonical)| canonical == trimmed)",
            "        .map(|&(alias, _)| alias)",
            "}",
            "",
        ]
    )
    return "\n".join(lines)


def generate_ts_web(
    version: str, entries: list[dict[str, Any]], zh_entries: dict[str, Any]
) -> str:
    lines: list[str] = [
        f"// @generated by TokenBoom/rabbitcontrol-spec v{version} — DO NOT EDIT",
        "",
        f"export const SPEC_VERSION = {ts_str(version)} as const;",
        "",
        "export type ErrorPlatform =",
        "  | 'macos'",
        "  | 'windows'",
        "  | 'linux'",
        "  | 'android'",
        "  | 'ios'",
        "  | 'web'",
        "  | 'generic';",
        "",
        "export type OverridePlatform = Exclude<ErrorPlatform, 'generic'>;",
        "",
        "export type ErrorSeverity = 'info' | 'warning' | 'error' | 'critical';",
        "",
        "export type ErrorPresentation = 'inline' | 'toast' | 'banner' | 'modal';",
        "",
        "export type ErrorAction =",
        "  | 'none'",
        "  | 'retry'",
        "  | 'relogin'",
        "  | 'change_password'",
        "  | 'open_settings'",
        "  | 'open_permissions'",
        "  | 'contact_admin';",
        "",
        "export interface ErrorCopy {",
        "  readonly title: string;",
        "  readonly message: string;",
        "  readonly suggestion: string;",
        "}",
        "",
        "export interface ErrorPlatformCopyOverride {",
        "  readonly title?: string;",
        "  readonly message?: string;",
        "  readonly suggestion?: string;",
        "}",
        "",
        "export interface ErrorCatalogEntry {",
        "  readonly code: ErrorCode;",
        "  readonly domain: string;",
        "  readonly wireAliases: readonly string[];",
        "  readonly severity: ErrorSeverity;",
        "  readonly presentation: ErrorPresentation;",
        "  readonly action: ErrorAction;",
        "  readonly retryable: boolean;",
        "  readonly params: readonly string[];",
        "  readonly zhCn: ErrorCopy;",
        "  readonly platformOverrides: Readonly<Partial<Record<OverridePlatform, ErrorPlatformCopyOverride>>>;",
        "}",
        "",
        "export interface UiError {",
        "  readonly code: string;",
        "  readonly title: string;",
        "  readonly message: string;",
        "  readonly suggestion: string;",
        "  readonly severity: ErrorSeverity;",
        "  readonly presentation: ErrorPresentation;",
        "  readonly action: ErrorAction;",
        "  readonly retryable: boolean;",
        "  readonly status?: number;",
        "  readonly detail?: string;",
        "}",
        "",
        "export const ERROR_CODES = {",
    ]

    for entry in entries:
        code = entry["code"]
        lines.append(f"  {to_upper_snake(code)}: {ts_str(code)},")
    lines.extend(
        [
            "} as const;",
            "",
            "export type ErrorCode = (typeof ERROR_CODES)[keyof typeof ERROR_CODES];",
            "",
            "export const WIRE_ALIASES: Readonly<Record<string, ErrorCode>> = {",
        ]
    )

    for entry in entries:
        code = entry["code"]
        for alias in entry["wire_aliases"]:
            lines.append(f"  {ts_str(alias)}: {ts_str(code)},")

    lines.extend(
        [
            "};",
            "",
            "export const ERROR_CATALOG: Readonly<Record<ErrorCode, ErrorCatalogEntry>> = {",
        ]
    )

    for entry in entries:
        code = entry["code"]
        copy = zh_entries[code]
        aliases_ts = ", ".join(ts_str(a) for a in entry["wire_aliases"])
        params_ts = ", ".join(ts_str(p) for p in entry["params"])
        overrides = copy.get("platform_overrides") or {}

        lines.append(f"  {ts_str(code)}: {{")
        lines.append(f"    code: {ts_str(code)},")
        lines.append(f"    domain: {ts_str(entry['domain'])},")
        lines.append(f"    wireAliases: [{aliases_ts}],")
        lines.append(f"    severity: {ts_str(entry['severity'])},")
        lines.append(f"    presentation: {ts_str(entry['presentation'])},")
        lines.append(f"    action: {ts_str(entry['action'])},")
        lines.append(f"    retryable: {'true' if entry['retryable'] else 'false'},")
        lines.append(f"    params: [{params_ts}],")
        lines.append("    zhCn: {")
        lines.append(f"      title: {ts_str(copy['title'])},")
        lines.append(f"      message: {ts_str(copy['message'])},")
        lines.append(f"      suggestion: {ts_str(copy['suggestion'])},")
        lines.append("    },")
        if not overrides:
            lines.append("    platformOverrides: {},")
        else:
            lines.append("    platformOverrides: {")
            for plat in VALID_OVERRIDE_PLATFORMS:
                if plat not in overrides:
                    continue
                ov = overrides[plat]
                lines.append(f"      {plat}: {{")
                for field in ("title", "message", "suggestion"):
                    if field in ov:
                        lines.append(f"        {field}: {ts_str(ov[field])},")
                lines.append("      },")
            lines.append("    },")
        lines.append("  },")

    lines.extend(
        [
            "};",
            "",
            "function isErrorCode(value: string): value is ErrorCode {",
            "  return Object.prototype.hasOwnProperty.call(ERROR_CATALOG, value);",
            "}",
            "",
            "export function resolveWireAlias(wireCode: string): ErrorCode | undefined {",
            "  const trimmed = wireCode.trim().toLowerCase();",
            "  if (!trimmed) {",
            "    return undefined;",
            "  }",
            "  if (isErrorCode(trimmed)) {",
            "    return trimmed;",
            "  }",
            "  return Object.prototype.hasOwnProperty.call(WIRE_ALIASES, trimmed)",
            "    ? WIRE_ALIASES[trimmed]",
            "    : undefined;",
            "}",
            "",
            "export function lookupErrorEntry(codeOrAlias: string): ErrorCatalogEntry | undefined {",
            "  const canonical = resolveWireAlias(codeOrAlias);",
            "  return canonical ? ERROR_CATALOG[canonical] : undefined;",
            "}",
            "",
            "export function resolveZhCnCopy(",
            "  codeOrAlias: string,",
            "  platform: ErrorPlatform = 'web',",
            "): ErrorCopy | undefined {",
            "  const entry = lookupErrorEntry(codeOrAlias);",
            "  if (!entry) {",
            "    return undefined;",
            "  }",
            "  if (platform === 'generic') {",
            "    return entry.zhCn;",
            "  }",
            "  const override = entry.platformOverrides[platform];",
            "  if (!override) {",
            "    return entry.zhCn;",
            "  }",
            "  return {",
            "    title: override.title ?? entry.zhCn.title,",
            "    message: override.message ?? entry.zhCn.message,",
            "    suggestion: override.suggestion ?? entry.zhCn.suggestion,",
            "  };",
            "}",
            "",
            "export function formatErrorTemplate(",
            "  template: string,",
            "  params?: Readonly<Record<string, string | number>>,",
            "): string {",
            "  if (!params) {",
            "    return template;",
            "  }",
            "  return template.replace(/\\{([a-z][a-z0-9_]*)\\}/g, (match, key: string) => {",
            "    if (!Object.prototype.hasOwnProperty.call(params, key)) {",
            "      return match;",
            "    }",
            "    const value = params[key];",
            "    return value === undefined ? match : String(value);",
            "  });",
            "}",
            "",
            "export interface BuildUiErrorOptions {",
            "  readonly platform?: ErrorPlatform;",
            "  readonly params?: Readonly<Record<string, string | number>>;",
            "  readonly status?: number;",
            "  readonly detail?: string;",
            "}",
            "",
            "export function buildUiError(",
            "  codeOrAlias: string,",
            "  options?: BuildUiErrorOptions,",
            "): UiError {",
            "  const platform = options?.platform ?? 'web';",
            "  const entry = lookupErrorEntry(codeOrAlias) ?? ERROR_CATALOG[ERROR_CODES.COMMON_UNKNOWN];",
            "  const copy = resolveZhCnCopy(entry.code, platform) ?? entry.zhCn;",
            "  return {",
            "    code: entry.code,",
            "    title: formatErrorTemplate(copy.title, options?.params),",
            "    message: formatErrorTemplate(copy.message, options?.params),",
            "    suggestion: formatErrorTemplate(copy.suggestion, options?.params),",
            "    severity: entry.severity,",
            "    presentation: entry.presentation,",
            "    action: entry.action,",
            "    retryable: entry.retryable,",
            "    ...(options?.status !== undefined ? { status: options.status } : {}),",
            "    ...(options?.detail !== undefined ? { detail: options.detail } : {}),",
            "  };",
            "}",
            "",
        ]
    )
    return "\n".join(lines)


def generate_kotlin_android(version: str, entries: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        f"// @generated by TokenBoom/rabbitcontrol-spec v{version} — DO NOT EDIT",
        "",
        "package com.rabbitcontrol.android.error",
        "",
        "enum class RcErrorPlatform(val wireValue: String) {",
        '    MACOS("macos"),',
        '    WINDOWS("windows"),',
        '    LINUX("linux"),',
        '    ANDROID("android"),',
        '    IOS("ios"),',
        '    WEB("web"),',
        '    GENERIC("generic");',
        "",
        "    companion object {",
        "        fun fromWireValue(value: String?): RcErrorPlatform {",
        "            val normalized = value?.trim()?.lowercase() ?: return GENERIC",
        "            return entries.firstOrNull { it.wireValue == normalized } ?: GENERIC",
        "        }",
        "    }",
        "}",
        "",
        "enum class RcErrorSeverity(val wireValue: String) {",
        '    INFO("info"),',
        '    WARNING("warning"),',
        '    ERROR("error"),',
        '    CRITICAL("critical");',
        "",
        "    companion object {",
        "        fun fromWireValue(value: String?): RcErrorSeverity {",
        "            val normalized = value?.trim()?.lowercase() ?: return ERROR",
        "            return entries.firstOrNull { it.wireValue == normalized } ?: ERROR",
        "        }",
        "    }",
        "}",
        "",
        "enum class RcErrorPresentation(val wireValue: String) {",
        '    INLINE("inline"),',
        '    TOAST("toast"),',
        '    BANNER("banner"),',
        '    MODAL("modal");',
        "",
        "    companion object {",
        "        fun fromWireValue(value: String?): RcErrorPresentation {",
        "            val normalized = value?.trim()?.lowercase() ?: return TOAST",
        "            return entries.firstOrNull { it.wireValue == normalized } ?: TOAST",
        "        }",
        "    }",
        "}",
        "",
        "enum class RcErrorAction(val wireValue: String) {",
        '    NONE("none"),',
        '    RETRY("retry"),',
        '    RELOGIN("relogin"),',
        '    CHANGE_PASSWORD("change_password"),',
        '    OPEN_SETTINGS("open_settings"),',
        '    OPEN_PERMISSIONS("open_permissions"),',
        '    CONTACT_ADMIN("contact_admin");',
        "",
        "    companion object {",
        "        fun fromWireValue(value: String?): RcErrorAction {",
        "            val normalized = value?.trim()?.lowercase() ?: return NONE",
        "            return entries.firstOrNull { it.wireValue == normalized } ?: NONE",
        "        }",
        "    }",
        "}",
        "",
        "data class RcUiError(",
        "    val code: String,",
        "    val title: String,",
        "    val message: String,",
        "    val suggestion: String,",
        "    val severity: RcErrorSeverity,",
        "    val presentation: RcErrorPresentation,",
        "    val action: RcErrorAction,",
        "    val retryable: Boolean,",
        "    val status: Int? = null,",
        "    val detail: String? = null,",
        ") {",
        "    companion object {",
        "        fun fromWireFields(",
        "            code: String,",
        "            title: String,",
        "            message: String,",
        "            suggestion: String,",
        "            severity: String?,",
        "            presentation: String?,",
        "            action: String?,",
        "            retryable: Boolean,",
        "            status: Int? = null,",
        "            detail: String? = null,",
        "        ): RcUiError = RcUiError(",
        "            code = code,",
        "            title = title,",
        "            message = message,",
        "            suggestion = suggestion,",
        "            severity = RcErrorSeverity.fromWireValue(severity),",
        "            presentation = RcErrorPresentation.fromWireValue(presentation),",
        "            action = RcErrorAction.fromWireValue(action),",
        "            retryable = retryable,",
        "            status = status,",
        "            detail = detail,",
        "        )",
        "    }",
        "}",
        "",
        "/**",
        " * Zero-dependency wire DTO whose JSON field names match Rust/Swift/TS `snake_case`",
        " * payloads byte-for-byte. Deserialize directly with Gson, Moshi, or kotlinx.serialization,",
        " * then call [toUiError] to map enum fields safely with unknown-value fallbacks.",
        " */",
        "data class RcUiErrorWireDto(",
        "    val code: String = RcErrorCodes.COMMON_UNKNOWN,",
        "    val title: String = \"\",",
        "    val message: String = \"\",",
        "    val suggestion: String = \"\",",
        "    val severity: String? = null,",
        "    val presentation: String? = null,",
        "    val action: String? = null,",
        "    val retryable: Boolean = false,",
        "    val status: Int? = null,",
        "    val detail: String? = null,",
        ") {",
        "    fun toUiError(): RcUiError = RcUiError.fromWireFields(",
        "        code = code,",
        "        title = title,",
        "        message = message,",
        "        suggestion = suggestion,",
        "        severity = severity,",
        "        presentation = presentation,",
        "        action = action,",
        "        retryable = retryable,",
        "        status = status,",
        "        detail = detail,",
        "    )",
        "}",
        "",
        "object RcErrorCodes {",
        f"    const val SPEC_VERSION: String = {kt_str(version)}",
        "",
    ]

    for entry in entries:
        code = entry["code"]
        lines.append(f"    const val {to_upper_snake(code)}: String = {kt_str(code)}")

    lines.extend(
        [
            "",
            "    val wireAliases: Map<String, String> = mapOf(",
        ]
    )
    alias_entries: list[tuple[str, str]] = []
    for entry in entries:
        for alias in entry["wire_aliases"]:
            alias_entries.append((alias, entry["code"]))
    for idx, (alias, code) in enumerate(alias_entries):
        comma = "," if idx < len(alias_entries) - 1 else ""
        lines.append(f"        {kt_str(alias)} to {kt_str(code)}{comma}")

    lines.extend(
        [
            "    )",
            "",
            "    private val canonicalCodes: Set<String> = setOf(",
        ]
    )
    for idx, entry in enumerate(entries):
        comma = "," if idx < len(entries) - 1 else ""
        lines.append(f"        {kt_str(entry['code'])}{comma}")
    lines.extend(
        [
            "    )",
            "",
            "    fun resolveWireAlias(wireCode: String): String? {",
            "        val normalized = wireCode.trim().lowercase()",
            "        if (normalized.isEmpty()) return null",
            "        if (normalized in canonicalCodes) return normalized",
            "        return wireAliases[normalized]",
            "    }",
            "}",
            "",
        ]
    )
    return "\n".join(lines)


def generate_swift_ios(version: str, entries: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        f"// @generated by TokenBoom/rabbitcontrol-spec v{version} — DO NOT EDIT",
        "",
        "import Foundation",
        "",
        "public enum RCErrorPlatform: String, Codable, Sendable, Equatable, Hashable, CaseIterable {",
        '    case macos = "macos"',
        '    case windows = "windows"',
        '    case linux = "linux"',
        '    case android = "android"',
        '    case ios = "ios"',
        '    case web = "web"',
        '    case generic = "generic"',
        "",
        "    public init(from decoder: Decoder) throws {",
        "        let container = try decoder.singleValueContainer()",
        "        let rawValue = try container.decode(String.self)",
        "            .trimmingCharacters(in: .whitespacesAndNewlines)",
        "            .lowercased()",
        "        self = Self(rawValue: rawValue) ?? .generic",
        "    }",
        "}",
        "",
        "public enum RCErrorSeverity: String, Codable, Sendable, Equatable, Hashable, CaseIterable {",
        '    case info = "info"',
        '    case warning = "warning"',
        '    case error = "error"',
        '    case critical = "critical"',
        "",
        "    public init(from decoder: Decoder) throws {",
        "        let container = try decoder.singleValueContainer()",
        "        let rawValue = try container.decode(String.self)",
        "            .trimmingCharacters(in: .whitespacesAndNewlines)",
        "            .lowercased()",
        "        self = Self(rawValue: rawValue) ?? .error",
        "    }",
        "}",
        "",
        "public enum RCErrorPresentation: String, Codable, Sendable, Equatable, Hashable, CaseIterable {",
        '    case inline = "inline"',
        '    case toast = "toast"',
        '    case banner = "banner"',
        '    case modal = "modal"',
        "",
        "    public init(from decoder: Decoder) throws {",
        "        let container = try decoder.singleValueContainer()",
        "        let rawValue = try container.decode(String.self)",
        "            .trimmingCharacters(in: .whitespacesAndNewlines)",
        "            .lowercased()",
        "        self = Self(rawValue: rawValue) ?? .toast",
        "    }",
        "}",
        "",
        "public enum RCErrorAction: String, Codable, Sendable, Equatable, Hashable, CaseIterable {",
        '    case none = "none"',
        '    case retry = "retry"',
        '    case relogin = "relogin"',
        '    case changePassword = "change_password"',
        '    case openSettings = "open_settings"',
        '    case openPermissions = "open_permissions"',
        '    case contactAdmin = "contact_admin"',
        "",
        "    public init(from decoder: Decoder) throws {",
        "        let container = try decoder.singleValueContainer()",
        "        let rawValue = try container.decode(String.self)",
        "            .trimmingCharacters(in: .whitespacesAndNewlines)",
        "            .lowercased()",
        "        self = Self(rawValue: rawValue) ?? .none",
        "    }",
        "}",
        "",
        "public struct RCUiError: Codable, Sendable, Equatable, Hashable, LocalizedError {",
        "    public enum CodingKeys: String, CodingKey {",
        "        case code",
        "        case title",
        "        case message",
        "        case suggestion",
        "        case severity",
        "        case presentation",
        "        case action",
        "        case retryable",
        "        case status",
        "        case detail",
        "    }",
        "",
        "    public let code: String",
        "    public let title: String",
        "    public let message: String",
        "    public let suggestion: String",
        "    public let severity: RCErrorSeverity",
        "    public let presentation: RCErrorPresentation",
        "    public let action: RCErrorAction",
        "    public let retryable: Bool",
        "    public let status: Int?",
        "    public let detail: String?",
        "",
        "    public init(",
        "        code: String,",
        "        title: String,",
        "        message: String,",
        "        suggestion: String,",
        "        severity: RCErrorSeverity,",
        "        presentation: RCErrorPresentation,",
        "        action: RCErrorAction,",
        "        retryable: Bool,",
        "        status: Int? = nil,",
        "        detail: String? = nil",
        "    ) {",
        "        self.code = code",
        "        self.title = title",
        "        self.message = message",
        "        self.suggestion = suggestion",
        "        self.severity = severity",
        "        self.presentation = presentation",
        "        self.action = action",
        "        self.retryable = retryable",
        "        self.status = status",
        "        self.detail = detail",
        "    }",
        "",
        "    public var errorDescription: String? { message }",
        "    public var recoverySuggestion: String? { suggestion }",
        "}",
        "",
        "public enum RCErrorCodes: Sendable {",
        f"    public static let specVersion: String = {swift_str(version)}",
        "",
    ]

    for entry in entries:
        code = entry["code"]
        prop_name = to_lower_camel(code)
        lines.append(f"    public static let {prop_name}: String = {swift_str(code)}")

    lines.extend(
        [
            "",
            "    public static let wireAliases: [String: String] = [",
        ]
    )
    alias_entries: list[tuple[str, str]] = []
    for entry in entries:
        for alias in entry["wire_aliases"]:
            alias_entries.append((alias, entry["code"]))
    for idx, (alias, code) in enumerate(alias_entries):
        comma = "," if idx < len(alias_entries) - 1 else ""
        lines.append(f"        {swift_str(alias)}: {swift_str(code)}{comma}")

    lines.extend(
        [
            "    ]",
            "",
            "    private static let canonicalCodes: Set<String> = [",
        ]
    )
    for idx, entry in enumerate(entries):
        comma = "," if idx < len(entries) - 1 else ""
        lines.append(f"        {swift_str(entry['code'])}{comma}")
    lines.extend(
        [
            "    ]",
            "",
            "    public static func resolveWireAlias(_ wireCode: String) -> String? {",
            "        let normalized = wireCode.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()",
            "        guard !normalized.isEmpty else { return nil }",
            "        if canonicalCodes.contains(normalized) {",
            "            return normalized",
            "        }",
            "        return wireAliases[normalized]",
            "    }",
            "}",
            "",
        ]
    )
    return "\n".join(lines)


def render_all(spec_root: pathlib.Path) -> tuple[str, dict[str, str], list[dict[str, Any]]]:
    version, entries, zh_entries = load_and_validate(spec_root)
    outputs = {
        "rust-core/error_catalog.rs": generate_rust_core(version, entries, zh_entries),
        "rust-server/error_codes.rs": generate_rust_server(version, entries),
        "ts-web/errorCatalog.ts": generate_ts_web(version, entries, zh_entries),
        "kotlin-android/RcErrorModels.kt": generate_kotlin_android(version, entries),
        "swift-ios/RCErrorModels.swift": generate_swift_ios(version, entries),
    }
    return version, outputs, entries


def atomic_write_text(dest: pathlib.Path, content: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = content.replace("\r\n", "\n").encode("utf-8")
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate error contract and generate multi-language artifacts into dist/."
    )
    parser.add_argument(
        "--spec-root",
        type=pathlib.Path,
        default=SPEC_ROOT,
        help="Path to rabbitcontrol-spec root (default: repo root)",
    )
    parser.add_argument(
        "--out-dir",
        type=pathlib.Path,
        default=None,
        help="Output directory (default: <spec-root>/dist)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify existing dist/ files match generated output without writing.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate errors/catalog.json and errors/i18n/zh-CN.json without writing.",
    )
    args = parser.parse_args(argv)

    spec_root = args.spec_root.resolve()
    out_dir = (args.out_dir or (spec_root / "dist")).resolve()

    try:
        version, outputs, entries = render_all(spec_root)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    domains = sorted({e["domain"] for e in entries})
    alias_count = sum(len(e["wire_aliases"]) for e in entries)

    if args.validate_only:
        print(
            f"Validated spec v{version}: {len(entries)} error codes, "
            f"{alias_count} wire aliases across {len(domains)} domains."
        )
        return 0

    if args.check:
        drifted: list[str] = []
        for rel_path, expected in outputs.items():
            target = out_dir / rel_path
            if not target.is_file():
                drifted.append(f"missing artifact: {target}")
                continue
            actual = target.read_text(encoding="utf-8")
            if actual != expected:
                diff = "".join(
                    difflib.unified_diff(
                        actual.splitlines(keepends=True),
                        expected.splitlines(keepends=True),
                        fromfile=str(target),
                        tofile=f"generated/{rel_path}",
                        n=2,
                    )
                )
                drifted.append(f"drift in {rel_path}:\n{diff}")
        if drifted:
            print("ERROR: dist/ drift detected:\n" + "\n".join(drifted), file=sys.stderr)
            return 1
        print(
            f"OK: dist/ is up to date with spec v{version} "
            f"({len(outputs)} artifacts, {len(entries)} codes, {alias_count} wire aliases)."
        )
        return 0

    for rel_path, content in outputs.items():
        target = out_dir / rel_path
        atomic_write_text(target, content)

    print(
        f"Generated {len(outputs)} artifacts for spec v{version} into {out_dir} "
        f"({len(entries)} codes, {alias_count} wire aliases, {len(domains)} domains)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
