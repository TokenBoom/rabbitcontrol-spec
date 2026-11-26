# TokenBoom/rabbitcontrol-spec

Cross-repository single source of truth for RabbitControl error codes, wire-protocol alias mappings, UI presentation semantics, localized copy (`zh-CN` with per-platform overrides), and zero-dependency multi-language code generation.

## Repository Layout

```text
rabbitcontrol-spec/
├── VERSION                         # Semantic contract version (e.g. 1.0.0)
├── errors/
│   ├── schema.json                 # JSON Schema (Draft 2020-12) for catalog & i18n
│   ├── catalog.json                # Canonical error codes, wire aliases, severity/presentation/action/params
│   └── i18n/
│       └── zh-CN.json              # Simplified Chinese titles, messages, suggestions & platform overrides
├── codegen/
│   └── generate.py                 # Pure Python 3 stdlib code generator (zero external dependencies)
├── dist/
│   ├── rust-core/error_catalog.rs  # For TokenBoom/rabbitcontrol-core (serde + lookup + zh-CN copy)
│   ├── rust-server/error_codes.rs  # For TokenBoom/rabbitcontrol-server (zero-dependency constants)
│   ├── ts-web/errorCatalog.ts      # For TokenBoom/rabbitcontrol-server/web (strict TS, zero any)
│   ├── kotlin-android/RcErrorModels.kt # For Android client (RcUiError + enums + constants)
│   └── swift-ios/RCErrorModels.swift   # For iOS client (Swift 6 Sendable + Codable RCUiError)
├── scripts/
│   ├── sync-to-repo.py             # Copies artifacts to downstream repos & manages SHA-256 spec-lock.json
│   └── verify.sh                   # End-to-end validation, drift check & multi-language compile checks
└── .github/workflows/ci.yml
```

## Quick Start

### 1. Regenerate `dist/` after editing `errors/`

```bash
python3 codegen/generate.py
```

### 2. Run Full Verification

```bash
./scripts/verify.sh
```

`verify.sh` checks:
1. Catalog & `zh-CN` integrity (no duplicate codes, no conflicting `wire_aliases`, every code has `zh-CN` copy, every `{param}` placeholder is declared in `params`, valid enums/platforms).
2. Zero drift between `errors/` and committed `dist/` outputs (`codegen/generate.py --check`).
3. `rustfmt --check` and `rustc --edition 2021 --crate-type lib -D warnings -D missing-docs -D unsafe-code` + runtime smoke tests on both Rust artifacts.
4. TypeScript zero-`any` and `tsc` / Node native TS check, Swift 6 `-typecheck` (when `swiftc` is installed), and Kotlin check.
5. `scripts/sync-to-repo.py` sync, lock verification, and tamper detection.

### 3. Sync an Artifact into a Downstream Repo

```bash
# Sync rust-core catalog into rabbitcontrol-core
python3 scripts/sync-to-repo.py \
  --repo ../rabbitcontrol-core \
  --artifact rust-core \
  --target crates/rc-client-core/src/error_catalog.rs

# Verify downstream CI has no hand edits against spec-lock.json
python3 scripts/sync-to-repo.py \
  --repo ../rabbitcontrol-core \
  --check
```

## Artifact Keys

| Artifact Key | Source in `dist/` | Intended Downstream Repo |
|---|---|---|
| `rust-core` | `dist/rust-core/error_catalog.rs` | `TokenBoom/rabbitcontrol-core` |
| `rust-server` | `dist/rust-server/error_codes.rs` | `TokenBoom/rabbitcontrol-server` |
| `ts-web` | `dist/ts-web/errorCatalog.ts` | `TokenBoom/rabbitcontrol-server` (`web/`) |
| `kotlin-android` | `dist/kotlin-android/RcErrorModels.kt` | Android client |
| `swift-ios` | `dist/swift-ios/RCErrorModels.swift` | iOS / Apple client |
