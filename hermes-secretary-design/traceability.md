# v2.3 要件トレーサビリティ

`hermes_secretary_requirements_v2_3.md`を唯一の要件正本とする。Statusは本パッケージ
内の設計契約への反映を表し、実環境E2Eの完了を意味しない。

| Requirement | Design | Machine contract | Verification | Status |
|---|---|---|---|---|
| FR-001 Discord Channel Routing | architecture、EXT-03/04 | profiles schema | Multiplex routing | designed |
| FR-002 Profile分離 | architecture、Profile prompts | profiles/toolsets | Tool isolation | designed |
| FR-003 Tool制限 | Toolset config、threat model | toolsets.yml | Inventory tests | designed |
| FR-004 General Profile | General prompt、EXT-05〜09 | permissions.yml | General behavior | designed |
| FR-005 `invoke_profile` | EXT-01 | Profile Result schema | Invocation cases | designed |
| FR-006 Config Registry | EXT-02/03 | 3 config schemas | Static/apply tests | designed |
| FR-007 Dynamic Profile/Channel | EXT-05/06 | Control Plane OpenAPI | Quarantine/rollback | designed |
| FR-008 Profile Lifecycle | EXT-06 state machine | Control Plane OpenAPI | State transitions | designed |
| FR-009 Cron | EXT-07 | permissions/toolsets | Fixed target/delivery | designed |
| FR-010 Skill管理 | EXT-08 | tool install policy | Profile-scope tests | designed |
| FR-011 Tool追加 | EXT-09 | request contract | Preview/approval | designed |
| FR-012 Tool導入Policy | EXT-09 | permissions schema | Deny/approval matrix | designed |
| FR-013 Progress/Streaming | architecture、EXT-01 | API/SSE contract | Event relay/cancel | designed |
| FR-014 Session | architecture、ephemeral contract | invocation context | Namespace/child session | designed |
| FR-015 Attachment | EXT-11 | Shared Reference schema | MIME/size/quarantine | designed |
| FR-016 Model Provider | Cursor Direct design、Provider Plugin、OMP contract | models schema、Provider Plugin、bundle hash | Direct bridge and Hermes CLI contracts | designed |
| FR-017 Shared Reference | EXT-12 | OpenAPI、Reference schema | Resolution/data policy | designed |
| FR-018 Discussion/MoA | EXT-13〜15、prompts | Evidence schema | Activation/isolation | designed |
| FR-019 Fail-closed Route Guard | EXT-04 | profiles schema/hash contract | Drift/dangling route | designed |

## Non-functional requirements

| Requirement | Design location | Verification |
|---|---|---|
| Security 12.1 Logical isolation | threat model、toolsets | Credential/Session/Tool inventory |
| Security 12.2 Multiplex boundary | threat model、EXT-09/15 | Plugin/MCP/Shell negative tests |
| Security 12.3 Network | deployment runbook/systemd | Listener、NSG、metadata deny |
| Security 12.4 Secret | runbook、Audit schema | Log/config secret scan |
| Security 12.5 SSRF/Path | EXT-01、profiles schema | URL/Slash/`..` negative tests |
| Security 12.6 Privilege escalation | permissions.yml | General capability approval |
| Availability 13 | runbook、state machine | Restart/rollback/degraded mode |
| Performance 14 | invocation/Cursor limits | Loopback latency、queue、SSE |
| Audit 15 | EXT-16、Audit schema | Allowlist/redaction/immutability |
| Acceptance 16 | testing/acceptance.md | Staging/Test Guild suite |
| Phases 17 | README apply order、runbook | Phase gate evidence |

## v2.1廃止項目

| Deprecated design | v2.3 replacement | Guard |
|---|---|---|
| 独自Agent Router | Hermes Multiplex Profile Routes | Route生成にLLM/Routerコードを禁止 |
| Profile別固定Port | Shared Listener `/p/{profile}` | Base URL const schema |
| Trusted Routing Metadata | Tool Context + Registry | Callerを入力Schemaから除外 |
| 独自SSE Proxy/Store | Hermes標準Progress/SSE | 独自Event正本を作らない |
| 独自Model fan-out/Aggregator | Hermes標準MoA | `discussion_moa`は`moa`だけ |
| Secondary Gateway Process | 単一Multiplex Gateway | systemd Unitを一つだけ定義 |

## Source pins

- Hermes Agent `0.19.0`, release `2026.7.20`,
  commit `3ef6bbd201263d354fd83ec55b3c306ded2eb72a`
- Hermes Model Provider Plugin:
  <https://github.com/NousResearch/hermes-agent/blob/3ef6bbd201263d354fd83ec55b3c306ded2eb72a/website/docs/developer-guide/model-provider-plugin.md>
- Hermes Prompt Assembly:
  <https://github.com/NousResearch/hermes-agent/blob/3ef6bbd201263d354fd83ec55b3c306ded2eb72a/website/docs/developer-guide/prompt-assembly.md>
- Hermes Toolsets:
  <https://github.com/NousResearch/hermes-agent/blob/3ef6bbd201263d354fd83ec55b3c306ded2eb72a/website/docs/reference/toolsets-reference.md>
- Oh My Pi Cursor provider contract, pinned commit `667111575ebba136dadfd6989379e7f67e0d40d9`:
  <https://github.com/can1357/oh-my-pi>
