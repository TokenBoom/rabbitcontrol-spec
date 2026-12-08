#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/rc-spec-verify.XXXXXX")"
cleanup() {
    rm -rf "$TMP_DIR"
}
trap cleanup EXIT

echo "==> [1/7] Validating error catalog & zh-CN i18n integrity"
python3 codegen/generate.py --validate-only

echo "==> [2/7] Checking dist/ generation drift"
python3 codegen/generate.py --check

echo "==> [3/7] Verifying Rust formatting (rustfmt --check)"
rustfmt --edition 2021 --check dist/rust-core/error_catalog.rs
rustfmt --edition 2021 --check dist/rust-server/error_codes.rs

echo "==> [4/7] Compiling, linting & smoke-testing dist/rust-server/error_codes.rs"
rustc --edition 2021 \
    --crate-name rc_spec_server_error_codes \
    --crate-type lib \
    -D warnings \
    -D missing-docs \
    -D unsafe-code \
    dist/rust-server/error_codes.rs \
    -o "$TMP_DIR/librc_spec_server_error_codes.rlib"

if command -v clippy-driver >/dev/null 2>&1; then
    clippy-driver --edition 2021 \
        --crate-name rc_spec_server_error_codes \
        --crate-type lib \
        -D warnings \
        -D missing-docs \
        -D unsafe-code \
        dist/rust-server/error_codes.rs \
        -o "$TMP_DIR/librc_spec_server_error_codes_clippy.rlib"
    echo "  clippy-driver (rust-server): OK"
fi

cat >"$TMP_DIR/test_server.rs" <<'EOF'
extern crate rc_spec_server_error_codes as codes;

fn main() {
    let expected_version = std::fs::read_to_string("VERSION").expect("read VERSION");
    assert_eq!(codes::SPEC_VERSION, expected_version.trim());
    assert_eq!(
        codes::canonical_for_wire(codes::wire::INVALID_CREDENTIALS),
        Some(codes::canonical::AUTH_INVALID_CREDENTIALS)
    );
    assert_eq!(
        codes::canonical_for_wire("WRONG_PASSWORD"),
        Some(codes::canonical::AUTH_INVALID_CREDENTIALS)
    );
    assert_eq!(
        codes::canonical_for_wire(codes::wire::PEER_OFFLINE),
        Some(codes::canonical::SIGNAL_PEER_OFFLINE)
    );
    assert_eq!(
        codes::canonical_for_wire(codes::wire::RELAY_TOKEN_ERROR),
        Some(codes::canonical::RELAY_TOKEN_ERROR)
    );
    assert_eq!(
        codes::canonical_for_wire(codes::wire::DEVICE_REBOUND),
        Some(codes::canonical::DEVICE_REBOUND)
    );
    assert_eq!(
        codes::canonical_for_wire(codes::wire::NETWORK_ERROR),
        Some(codes::canonical::NETWORK_UNREACHABLE)
    );
    assert_eq!(
        codes::canonical_for_wire(codes::wire::AUTH_SUPERSEDED),
        Some(codes::canonical::AUTH_SUPERSEDED)
    );
    assert_eq!(
        codes::primary_wire_alias(codes::canonical::AUTH_PASSWORD_CHANGE_REQUIRED),
        Some(codes::wire::PASSWORD_CHANGE_REQUIRED)
    );
    assert_eq!(codes::canonical_for_wire("nonexistent_code"), None);
}
EOF
rustc --edition 2021 \
    --extern rc_spec_server_error_codes="$TMP_DIR/librc_spec_server_error_codes.rlib" \
    "$TMP_DIR/test_server.rs" \
    -o "$TMP_DIR/test_server"
"$TMP_DIR/test_server"

echo "==> [5/7] Compiling, linting & smoke-testing dist/rust-core/error_catalog.rs"
# Offline zero-dependency proc-macro stub for serde::{Serialize, Deserialize} + #[serde(...)]
# so rustc and clippy-driver verify the exact unmodified dist/rust-core/error_catalog.rs offline.
cat >"$TMP_DIR/serde_derive_stub.rs" <<'EOF'
extern crate proc_macro;
use proc_macro::TokenStream;

#[proc_macro_derive(Serialize, attributes(serde))]
pub fn derive_serialize(_input: TokenStream) -> TokenStream {
    TokenStream::new()
}

#[proc_macro_derive(Deserialize, attributes(serde))]
pub fn derive_deserialize(_input: TokenStream) -> TokenStream {
    TokenStream::new()
}
EOF
rustc --edition 2021 \
    --crate-name serde_derive_stub \
    --crate-type proc-macro \
    "$TMP_DIR/serde_derive_stub.rs" \
    --out-dir "$TMP_DIR"

cat >"$TMP_DIR/serde_stub.rs" <<'EOF'
pub use serde_derive_stub::{Deserialize, Serialize};
EOF
PROC_MACRO_LIB="$(find "$TMP_DIR" -maxdepth 1 -name 'libserde_derive_stub.*' | head -n 1)"
rustc --edition 2021 \
    --crate-name serde \
    --crate-type lib \
    --extern serde_derive_stub="$PROC_MACRO_LIB" \
    -L dependency="$TMP_DIR" \
    "$TMP_DIR/serde_stub.rs" \
    -o "$TMP_DIR/libserde.rlib"

rustc --edition 2021 \
    --crate-name rc_spec_core_error_catalog \
    --crate-type lib \
    -D warnings \
    -D missing-docs \
    -D unsafe-code \
    --extern serde="$TMP_DIR/libserde.rlib" \
    -L dependency="$TMP_DIR" \
    dist/rust-core/error_catalog.rs \
    -o "$TMP_DIR/librc_spec_core_error_catalog.rlib"

if command -v clippy-driver >/dev/null 2>&1; then
    clippy-driver --edition 2021 \
        --crate-name rc_spec_core_error_catalog \
        --crate-type lib \
        -D warnings \
        -D missing-docs \
        -D unsafe-code \
        --extern serde="$TMP_DIR/libserde.rlib" \
        -L dependency="$TMP_DIR" \
        dist/rust-core/error_catalog.rs \
        -o "$TMP_DIR/librc_spec_core_error_catalog_clippy.rlib"
    echo "  clippy-driver (rust-core): OK"
fi

# Verify #[serde(other)] fallback variants exist on the LAST variant of all 4 enums (serde_derive requirement).
python3 - <<'EOF'
import pathlib, re, sys
src = pathlib.Path("dist/rust-core/error_catalog.rs").read_text(encoding="utf-8")
expected = [
    ("ErrorPlatform", "Generic"),
    ("ErrorSeverity", "Error"),
    ("ErrorPresentation", "Toast"),
    ("ErrorAction", "None"),
]
for enum_name, variant in expected:
    m = re.search(rf"pub enum {enum_name}\s*\{{(.*?)\}}", src, re.S)
    if not m or not re.search(rf"#\[serde\(other\)\]\s+{variant},\s*$", m.group(1)):
        print(f"ERROR: {enum_name}::{variant} must be the last variant with #[serde(other)]", file=sys.stderr)
        sys.exit(1)
print("  Rust #[serde(other)] last-variant fallback check: OK")
EOF

cat >"$TMP_DIR/test_core.rs" <<'EOF'
extern crate rc_spec_core_error_catalog as cat;

fn main() {
    let expected_version = std::fs::read_to_string("VERSION").expect("read VERSION");
    assert_eq!(cat::SPEC_VERSION, expected_version.trim());
    assert_eq!(
        cat::resolve_wire_alias("invalid_credentials"),
        Some(cat::codes::AUTH_INVALID_CREDENTIALS)
    );
    assert_eq!(
        cat::resolve_wire_alias("wrong_password"),
        Some(cat::codes::AUTH_INVALID_CREDENTIALS)
    );
    assert_eq!(
        cat::resolve_wire_alias("peer_offline"),
        Some(cat::codes::SIGNAL_PEER_OFFLINE)
    );
    assert_eq!(
        cat::resolve_wire_alias("relay_token_error"),
        Some(cat::codes::RELAY_TOKEN_ERROR)
    );
    assert_eq!(
        cat::resolve_wire_alias("device_rebound"),
        Some(cat::codes::DEVICE_REBOUND)
    );
    assert_eq!(
        cat::resolve_wire_alias("network_error"),
        Some(cat::codes::NETWORK_UNREACHABLE)
    );
    assert_eq!(
        cat::resolve_wire_alias("auth_superseded"),
        Some(cat::codes::AUTH_SUPERSEDED)
    );
    let entry = cat::lookup_error_entry(cat::codes::TOOL_FORBIDDEN).expect("tool.forbidden");
    assert_eq!(entry.domain, "tool");
    assert_eq!(entry.params, &["tool_name"]);
    let enc_init = cat::lookup_error_entry(cat::codes::CODEC_ENCODER_INIT_FAILED)
        .expect("codec.encoder_init_failed");
    assert_eq!(enc_init.domain, "codec");
    assert_eq!(enc_init.presentation, cat::ErrorPresentation::Banner);
    assert_eq!(enc_init.params, &["codec"]);
    assert_eq!(
        cat::resolve_wire_alias("hardware_encoder_init_failed"),
        Some(cat::codes::CODEC_ENCODER_INIT_FAILED)
    );
    let enc_macos = cat::resolve_zh_cn_copy(
        cat::codes::CODEC_ENCODER_INIT_FAILED,
        cat::ErrorPlatform::Macos,
    )
    .expect("macos encoder init copy");
    assert!(enc_macos.suggestion.contains("VideoToolbox"));
    let copy_web = cat::resolve_zh_cn_copy(cat::codes::AUTH_PASSWORD_CHANGE_REQUIRED, cat::ErrorPlatform::Web)
        .expect("web copy");
    let copy_generic = cat::resolve_zh_cn_copy(cat::codes::AUTH_PASSWORD_CHANGE_REQUIRED, cat::ErrorPlatform::Generic)
        .expect("generic copy");
    assert_ne!(copy_web.suggestion, copy_generic.suggestion);
    let rendered = cat::render_copy_template(
        cat::resolve_zh_cn_copy("peer_offline", cat::ErrorPlatform::Macos)
            .expect("peer_offline copy")
            .message,
        &[("device_id", "604 928 235")],
    );
    assert!(rendered.contains("604 928 235"), "rendered={rendered}");
    // Single-pass template safety: no secondary expansion of injected placeholders.
    let no_inject = cat::render_copy_template(
        "{a} and {b}",
        &[("a", "{b}"), ("b", "INJECTED")],
    );
    assert_eq!(no_inject, "{b} and INJECTED");
    assert_eq!(
        cat::render_copy_template("{{a}} {missing} {unclosed", &[("a", "OK")]),
        "{OK} {missing} {unclosed"
    );
}
EOF
rustc --edition 2021 \
    --extern rc_spec_core_error_catalog="$TMP_DIR/librc_spec_core_error_catalog.rlib" \
    -L dependency="$TMP_DIR" \
    "$TMP_DIR/test_core.rs" \
    -o "$TMP_DIR/test_core"
"$TMP_DIR/test_core"

echo "==> [6/7] Checking TypeScript, Swift, and Kotlin artifacts"
# Ensure zero `any` types in dist/ts-web/errorCatalog.ts
python3 - <<'EOF'
import pathlib, re, sys
ts = pathlib.Path("dist/ts-web/errorCatalog.ts").read_text(encoding="utf-8")
cleaned = re.sub(r"//.*", "", ts)
cleaned = re.sub(r"'([^'\\]|\\.)*'", "''", cleaned)
if re.search(r"\bany\b", cleaned):
    print("ERROR: forbidden 'any' type detected in dist/ts-web/errorCatalog.ts", file=sys.stderr)
    sys.exit(1)
print("  TS zero-any check: OK")
EOF

if command -v tsc >/dev/null 2>&1; then
    TSC_ARGS=(
        --noEmit
        --strict
        --target ES2022
        --module ESNext
        --isolatedModules
        --noUnusedLocals
        --noUnusedParameters
        --verbatimModuleSyntax
    )
    if tsc --help 2>/dev/null | grep -q "erasableSyntaxOnly"; then
        TSC_ARGS+=(--erasableSyntaxOnly)
    fi
    tsc "${TSC_ARGS[@]}" dist/ts-web/errorCatalog.ts
    echo "  tsc --strict check: OK"
fi

if command -v node >/dev/null 2>&1; then
    cp dist/ts-web/errorCatalog.ts "$TMP_DIR/errorCatalog.mts"
    node --input-type=module -e "
import fs from 'node:fs';
import * as m from '${TMP_DIR}/errorCatalog.mts';
const expectedVersion = fs.readFileSync('VERSION', 'utf8').trim();
if (m.SPEC_VERSION !== expectedVersion) process.exit(1);
if (m.resolveWireAlias('wrong_password') !== 'auth.invalid_credentials') process.exit(1);
if (m.resolveWireAlias('peer_offline') !== 'signal.peer_offline') process.exit(1);
if (m.resolveWireAlias('relay_token_error') !== 'relay.token_error') process.exit(1);
if (m.resolveWireAlias('device_rebound') !== 'device.rebound') process.exit(1);
if (m.resolveWireAlias('network_error') !== 'network.unreachable') process.exit(1);
if (m.resolveWireAlias('auth_superseded') !== 'auth.superseded') process.exit(1);
if (m.resolveWireAlias('constructor') !== undefined) process.exit(1);
if (m.resolveWireAlias('__proto__') !== undefined) process.exit(1);
const err = m.buildUiError('peer_offline', { params: { device_id: '123 456 789' } });
if (!err.message.includes('123 456 789')) process.exit(1);
const noProto = m.formatErrorTemplate('{toString} {device_id}', { device_id: 'OK' });
if (noProto !== '{toString} OK') process.exit(1);
const noInject = m.formatErrorTemplate('{a} and {b}', { a: '{b}', b: 'INJECTED' });
if (noInject !== '{b} and INJECTED') process.exit(1);
console.log('  node native TS runtime check: OK');
"
fi

if command -v swiftc >/dev/null 2>&1; then
    cat >"$TMP_DIR/test_swift.swift" <<'EOF'
import Foundation

@main
struct SpecSwiftSmoke {
    static func main() throws {
        let decoder = JSONDecoder()

        let knownJSON = """
        {
            "code": "auth.password_change_required",
            "title": "请先修改初始密码",
            "message": "首次登录必须修改初始密码",
            "suggestion": "请立即修改",
            "severity": "warning",
            "presentation": "modal",
            "action": "change_password",
            "retryable": false,
            "status": 403,
            "detail": "must_change_password"
        }
        """.data(using: .utf8)!
        let known = try decoder.decode(RCUiError.self, from: knownJSON)
        precondition(known.severity == .warning)
        precondition(known.presentation == .modal)
        precondition(known.action == .changePassword)
        precondition(known.status == 403)
        precondition(RCErrorCodes.resolveWireAlias("relay_token_error") == RCErrorCodes.relayTokenError)
        precondition(RCErrorCodes.resolveWireAlias("device_rebound") == RCErrorCodes.deviceRebound)

        let unknownJSON = """
        {
            "code": "future.unknown_code",
            "title": "Future",
            "message": "Unknown enum values must fall back safely",
            "suggestion": "Retry",
            "severity": "FUTURE_SEV",
            "presentation": "future_surface",
            "action": "future_action",
            "retryable": true
        }
        """.data(using: .utf8)!
        let fallback = try decoder.decode(RCUiError.self, from: unknownJSON)
        precondition(fallback.severity == .error)
        precondition(fallback.presentation == .toast)
        precondition(fallback.action == .none)

        let unknownPlat = try decoder.decode(RCErrorPlatform.self, from: "\"future_os\"".data(using: .utf8)!)
        precondition(unknownPlat == .generic)
    }
}
EOF
    if swiftc -swift-version 6 -warnings-as-errors dist/swift-ios/RCErrorModels.swift "$TMP_DIR/test_swift.swift" -o "$TMP_DIR/test_swift" 2>/dev/null; then
        "$TMP_DIR/test_swift"
        echo "  swiftc (Swift 6 strict concurrency + Codable fallback) check: OK"
    else
        swiftc -warnings-as-errors dist/swift-ios/RCErrorModels.swift "$TMP_DIR/test_swift.swift" -o "$TMP_DIR/test_swift"
        "$TMP_DIR/test_swift"
        echo "  swiftc (Codable fallback) check: OK"
    fi
fi

if command -v kotlinc >/dev/null 2>&1; then
    kotlinc dist/kotlin-android/RcErrorModels.kt -d "$TMP_DIR/rc_error_models.jar"
    echo "  kotlinc compile check: OK"
else
    python3 - <<'EOF'
import pathlib, sys
version = pathlib.Path("VERSION").read_text(encoding="utf-8").strip()
kt = pathlib.Path("dist/kotlin-android/RcErrorModels.kt").read_text(encoding="utf-8")
required_tokens = [
    f"// @generated by TokenBoom/rabbitcontrol-spec v{version} — DO NOT EDIT",
    "package com.rabbitcontrol.android.error",
    "data class RcUiError(",
    "fun fromWireFields(",
    "data class RcUiErrorWireDto(",
    "fun toUiError(): RcUiError",
    "val code: String,",
    "val title: String,",
    "val message: String,",
    "val suggestion: String,",
    "val severity: RcErrorSeverity,",
    "val presentation: RcErrorPresentation,",
    "val action: RcErrorAction,",
    "val retryable: Boolean,",
    "val status: Int? = null,",
    "val detail: String? = null,",
    "object RcErrorCodes {",
    "const val RELAY_TOKEN_ERROR: String = \"relay.token_error\"",
]
for tok in required_tokens:
    if tok not in kt:
        print(f"ERROR: Kotlin artifact missing token: {tok}", file=sys.stderr)
        sys.exit(1)
if kt.count("{") != kt.count("}") or kt.count("(") != kt.count(")"):
    print("ERROR: unbalanced delimiters in Kotlin artifact", file=sys.stderr)
    sys.exit(1)
print("  Kotlin structural check (kotlinc not installed): OK")
EOF
fi

echo "==> [7/7] Self-testing scripts/sync-to-repo.py (atomic sync, path safety, lock & tamper checks)"
FAKE_REPO="$TMP_DIR/fake-downstream"
mkdir -p "$FAKE_REPO"
python3 scripts/sync-to-repo.py \
    --repo "$FAKE_REPO" \
    --artifact rust-core \
    --target src/error_catalog.rs
python3 scripts/sync-to-repo.py \
    --repo "$FAKE_REPO" \
    --artifact ts-web \
    --target web/src/errorCatalog.ts
python3 scripts/sync-to-repo.py --repo "$FAKE_REPO" --check --compare-dist

# Negative path safety checks
for bad_target in "." "../escape.rs" ".git/config" "a\\b.rs" "/abs/path.rs" "src/" "src//dup.rs"; do
    if python3 scripts/sync-to-repo.py --repo "$FAKE_REPO" --artifact rust-core --target "$bad_target" >/dev/null 2>&1; then
        echo "ERROR: sync-to-repo.py accepted invalid target: $bad_target" >&2
        exit 1
    fi
done

# Tampered spec_version must fail --check --compare-dist
cp "$FAKE_REPO/spec-lock.json" "$TMP_DIR/lock-tampered-ver.json"
python3 - "$TMP_DIR/lock-tampered-ver.json" <<'EOF'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
d = json.loads(p.read_text(encoding="utf-8"))
d["spec_version"] = "0.0.1-tampered"
p.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
EOF
if python3 scripts/sync-to-repo.py --repo "$FAKE_REPO" --lock-file "$TMP_DIR/lock-tampered-ver.json" --check --compare-dist >/dev/null 2>&1; then
    echo "ERROR: sync-to-repo.py --check --compare-dist failed to detect tampered spec_version!" >&2
    exit 1
fi

# Duplicate target entry in spec-lock.json must fail --check
cp "$FAKE_REPO/spec-lock.json" "$TMP_DIR/lock-dup-target.json"
python3 - "$TMP_DIR/lock-dup-target.json" <<'EOF'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
d = json.loads(p.read_text(encoding="utf-8"))
d["files"].append(dict(d["files"][0]))
p.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
EOF
if python3 scripts/sync-to-repo.py --repo "$FAKE_REPO" --lock-file "$TMP_DIR/lock-dup-target.json" --check >/dev/null 2>&1; then
    echo "ERROR: sync-to-repo.py --check failed to detect duplicate target!" >&2
    exit 1
fi

# Hand-edited synced file must fail --check
echo "// hand edit" >>"$FAKE_REPO/src/error_catalog.rs"
if python3 scripts/sync-to-repo.py --repo "$FAKE_REPO" --check >/dev/null 2>&1; then
    echo "ERROR: sync-to-repo.py --check failed to detect tampered file!" >&2
    exit 1
fi
echo "  sync-to-repo.py security & tamper detection: OK"

echo "ALL VERIFICATION CHECKS PASSED!"
