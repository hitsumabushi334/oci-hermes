# v3.0 要件トレーサビリティ

現行要件の正本は [`要件定義書/hermes_secretary_requirements_v3_0.md`](要件定義書/hermes_secretary_requirements_v3_0.md) である。v2.3 は superseded な歴史資料であり、現行設計の実行経路ではない。Status は本パッケージ内の設計契約への反映を表し、実環境 E2E の完了を意味しない。

## Functional requirements

| Requirement | Design | Machine contract / owner | Verification | Status |
|---|---|---|---|---|
| FR-001 Hermes 0.21.2 pin | README、architecture、capability audit | `versions.lock.yml`、Hermes profile pin | version/pin checks | designed |
| FR-002 Native Profile/Bot isolation | architecture、threat model、v3 requirements | `policy/profiles.yml`、Hermes profile config | isolation、runtime inventory | designed |
| FR-003 Multiplex routing | architecture、EXT-03/04 | Hermes Gateway routes + policy hash | routing、drift、fail-closed | designed |
| FR-004 General routing | architecture、v3 requirements | profile capability expectations | self/specialist/delegation/Worker routing | designed |
| FR-005 Persistent specialist messaging | architecture、EXT-01 | Bot Chat + official Hermes CLI | Calendar continuity、Discord/Desktop dispatch | designed |
| FR-006 `delegate_task` | architecture、threat model | Hermes native delegation + policy ceiling | delegate task isolation | designed |
| FR-007 Worker/Kanban | architecture、EXT-16 | Hermes Worker + `~/.hermes/kanban.db` | Kanban restart、lease、idempotency | designed |
| FR-008 Hermes Cron | architecture、EXT-07/10 | Hermes cron job + fixed delivery | Cron target/delivery | designed |
| FR-009 Runtime capability inventory | v3 requirements、threat model | policy capability expectations + Hermes inventory | per-profile inventory | designed |
| FR-010 Governance tools | extensions EXT-02〜09 | policy files、Hermes CLI | preview/apply/rollback、approval | designed |
| FR-011 Calendar domain | v3 requirements、EXT-12 | Calendar Bot tools + external API | continuity、approval、source re-fetch | designed |
| FR-012 Mail domain | v3 requirements、EXT-12 | Mail Bot tools + external API | continuity、approval、source re-fetch | designed |
| FR-013 Discussion/MoA | v3 requirements、EXT-13〜15 | isolated `discussion_moa` profile | MoA isolation、bundle hash | designed |
| FR-014 Cross-Bot Resource Identity | architecture、EXT-12 | typed shared-reference contract | identity、TTL、provenance | designed |
| FR-015 Audit | threat model、EXT-16 | append-only audit schema/store | redaction、metadata、drift | designed |
| FR-016 Provider integration | README、architecture | Cursor/OpenCodex provider plugin、model aliases | provider contract/canary | designed |
| FR-020 Jev Router layer | architecture、`config/router.yml` | `router_layer/`、`secretary_router` plugin、`router` caller policy | 確率 0.6 未満・失敗・タイムアウト時の General fallback、送信先 policy、スレッド単位の sticky routing（0.8 切替・domain change）、切替時だけの上限付き handoff、認可前 dispatch の防止 | designed |
| FR-021 Persona response rendering | architecture、`services/persona/` | `secretary_persona` plugin、`opencodex-gemini-flash@1` | gateway ターンのみ書き換え、事実保持、fail-open、定時配信の `persona_render` | designed |
| FR-022 Bot Admin registry / Discord channel | architecture（Bot Admin による登録簿の変更） | `runtime/registry.py`、`runtime/registry_applier.py`、`registry` / `discord_channel` 操作、`config/discord-routes.yml` | 事前検証、stale 検出、Discord 失敗時は未書き込み、検証失敗で rollback、再インストール時の保護 | designed |

## Non-functional requirements

| Requirement | Design location | Verification |
|---|---|---|
| NFR-001 Least privilege / fail-closed | architecture、threat model、policy | runtime inventory、negative tool tests |
| NFR-002 Secret/data minimization | threat model、extensions、v3 requirements | secret scan、audit redaction、reference minimization |
| NFR-003 state.db no-write boundary | architecture、threat model | state.db concurrency E2E |
| NFR-004 Version/config/capability hashes | architecture、extensions | apply/rollback and drift checks |
| NFR-005 Idempotency and restart safety | architecture、migration note | Bot Chat、Kanban、Cron restart cases |
| NFR-006 Live E2E gating | testing/acceptance | `HERMES_E2E=1` gate; skipped live case is not PASS |

## Security controls

| Control | Boundary | Verification |
|---|---|---|
| Caller/target authorization | Hermes context + `message_specialist` policy | spoofing、target allowlist、audit |
| Bot Chat continuity | canonical Bot Chat title/profile identity | calendar/mail continuity + restart |
| Delegation ceiling | parent capability inheritance | `delegate_task` no-escalation |
| Worker isolation | Worker profile has Kanban but no business credential | capability inventory、Kanban E2E |
| Route safety | Hermes Multiplex + fail-closed policy | missing/disabled/unhealthy/hash drift |
| MCP/skill/toolset scope | profile-specific source/scope/egress | inventory + deny cases |
| state.db ownership | Hermes native process only | concurrent access/no oci write |
| External truth | domain Bot re-fetch before destructive action | Calendar/Mail negative cases |
| MoA isolation | `discussion_moa` MoA-only | no external tool、credential、recursive MoA |
| Secret and prompt redaction | audit + log policy | redaction scan |

## Source pins and new documents

- Current requirements: [要件定義書/hermes_secretary_requirements_v3_0.md](要件定義書/hermes_secretary_requirements_v3_0.md)
- Capability boundary: [docs/hermes-0.21.2-capability-audit.md](docs/hermes-0.21.2-capability-audit.md)
- Migration: [docs/migration-v2.3-to-v3.0.md](docs/migration-v2.3-to-v3.0.md)
- Architecture: [architecture/architecture.md](architecture/architecture.md)
- Threat model: [architecture/threat-model.md](architecture/threat-model.md)
- Extensions: [extensions/extensions.md](extensions/extensions.md)
- Acceptance: [testing/acceptance.md](testing/acceptance.md)
- Hermes Agent `0.21.2`, release `v2026.9.11`, commit `939e45c91d751fadd94dcd1b873ac3cb44846213`
- Oh My Pi Cursor provider contract: `667111575ebba136dadfd6989379e7f67e0d40d9`
