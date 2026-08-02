# Graph Report - oci-hermes  (2026-08-02)

## Corpus Check
- 153 files · ~81,962 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 2757 nodes · 3598 edges · 243 communities (219 shown, 24 thin omitted)
- Extraction: 98% EXTRACTED · 2% INFERRED · 0% AMBIGUOUS · INFERRED: 82 edges (avg confidence: 0.72)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `c3520a0f`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Security Controls
- Security Controls Cluster 1
- Schema Contracts
- properties
- Validation Tests
- Profile Policies Cluster 5
- properties
- Validation Tests Cluster 7
- Profile Policies Cluster 8
- Schema Contracts Cluster 9
- properties
- Calendar Agent Tools Design
- Cursor Runtime
- Validation Tests Cluster 13
- Cursor Provider Plugin
- Cursor Runtime Cluster 15
- required
- Hermes Secretary Design Requirements Index
- API Contracts Cluster 18
- Validation Tests Cluster 19
- type
- Schema Contracts Cluster 21
- Profile Policies Cluster 22
- RuntimeError
- Cursor Runtime Cluster 24
- Schema Contracts Cluster 25
- API Contracts Cluster 26
- Profile Policies Cluster 27
- enum
- Schema Contracts Cluster 29
- required
- Cursor Runtime Cluster 31
- Cursor Runtime Cluster 32
- Profile Policies Cluster 33
- properties
- Schema Contracts Cluster 35
- Schema Contracts Cluster 36
- Schema Contracts Cluster 37
- Schema Contracts Cluster 38
- Security Controls Cluster 39
- $defs
- properties
- Profile Policies Cluster 42
- Cursor Runtime Cluster 43
- Validation Tests Cluster 44
- Hermes Secretary Design Architecture Architecture
- required
- Profile Policies Cluster 47
- test_runtime_foundation.py
- reference_model_aliases
- Profile Policies Cluster 50
- Schema Contracts Cluster 51
- capabilities
- properties
- Schema Contracts Cluster 54
- enum
- Hermes Secretary Design Architecture Threat Model
- Profile Policies Cluster 57
- Schema Contracts Cluster 58
- Schema Contracts Cluster 59
- enum
- Profile Policies Cluster 61
- Profile Policies Cluster 62
- Schema Contracts Cluster 63
- Schema Contracts Cluster 64
- properties
- required
- shared-reference.schema.json
- properties
- Validation Tests Cluster 69
- API Contracts Cluster 70
- Validation Tests Cluster 71
- Profile Policies Cluster 72
- Schema Contracts Cluster 73
- Profile Policies Cluster 74
- Profile Policies Cluster 75
- Schema Contracts Cluster 76
- Profile Policies Cluster 77
- Profile Policies Cluster 78
- required
- Profile Policies Cluster 80
- Profile Policies Cluster 81
- required
- Schema Contracts Cluster 83
- Profile Policies Cluster 84
- Validation Tests Cluster 85
- Schema Contracts Cluster 86
- Schema Contracts Cluster 87
- Profile Policies Cluster 88
- Profile Policies Cluster 89
- API Contracts Cluster 90
- Profile Policies Cluster 91
- Profile Policies Cluster 92
- Schema Contracts Cluster 93
- Profile Policies Cluster 94
- Schema Contracts Cluster 95
- Schema Contracts Cluster 96
- Schema Contracts Cluster 97
- Schema Contracts Cluster 98
- Profile Policies Cluster 99
- API Contracts Cluster 100
- Schema Contracts Cluster 101
- required
- Validation Tests Cluster 103
- Validation Tests Cluster 104
- Validation Tests Cluster 105
- Profile Policies Cluster 106
- Profile Policies Cluster 107
- Profile Policies Cluster 108
- Profile Policies Cluster 109
- Profile Policies Cluster 110
- Profile Policies Cluster 111
- enum
- Profile Policies Cluster 113
- Schema Contracts Cluster 114
- providers
- audit-event.schema.json
- Schema Contracts Cluster 117
- Profile Policies Cluster 118
- Profile Policies Cluster 119
- Profile Policies Cluster 120
- Profile Policies Cluster 121
- Cursor Runtime Cluster 122
- Schema Contracts Cluster 123
- Profile Policies Cluster 124
- Schema Contracts Cluster 125
- Validation Tests Cluster 126
- Validation Tests Cluster 127
- test_validator_model_policy.py
- Implementation Details
- Implementation Details Cluster 130
- Profile Policies Cluster 131
- Profile Policies Cluster 132
- Profile Policies Cluster 133
- Profile Policies Cluster 134
- Profile Policies Cluster 135
- Schema Contracts Cluster 136
- Profile Policies Cluster 137
- $defs
- Validation Tests Cluster 139
- Validation Tests Cluster 140
- test_profile_behavior_cases.py
- Validation Tests Cluster 142
- Validation Tests Cluster 143
- Validation Tests Cluster 144
- Implementation Details Cluster 145
- Implementation Details Cluster 146
- Schema Contracts Cluster 147
- Schema Contracts Cluster 148
- models.schema.json
- Schema Contracts Cluster 150
- Schema Contracts Cluster 151
- Schema Contracts Cluster 152
- Schema Contracts Cluster 153
- Validation Tests Cluster 155
- Schema Contracts Cluster 157
- Profile Policies Cluster 158
- Schema Contracts Cluster 159
- Schema Contracts Cluster 160
- Profile Policies Cluster 161
- Schema Contracts Cluster 162
- Schema Contracts Cluster 163
- Schema Contracts Cluster 164
- Schema Contracts Cluster 165
- Schema Contracts Cluster 166
- Schema Contracts Cluster 167
- Schema Contracts Cluster 168
- Schema Contracts Cluster 169
- Schema Contracts Cluster 170
- Schema Contracts Cluster 171
- Schema Contracts Cluster 172
- Schema Contracts Cluster 173
- Schema Contracts Cluster 174
- Profile Policies Cluster 175
- Schema Contracts Cluster 176
- Schema Contracts Cluster 177
- Cursor Runtime Cluster 178
- Validation Tests Cluster 179
- Validation Tests Cluster 180
- Validation Tests Cluster 181
- Cursor Runtime Cluster 182
- Implementation Details Cluster 183
- Implementation Details Cluster 185
- Implementation Details Cluster 186
- Architecture Docs
- ExternalCalendarEvent
- google.py
- calendar_update_event.json
- ReferenceRepository
- properties
- calendar_list_events.json
- CalendarService
- calendar_delete_event.json
- calendar_get_event.json
- _datetime
- required
- Global Constraints
- actor
- CurrentDateTimeService
- test_calendar_domain.py
- Calendar Agent tools
- jobs/__init__.py
- jobs/README.md
- required
- CurrentDateTimeService
- oci/README.md
- test_hermes_plugins.py
- calendar_create_event.json
- allowedModelProvidersExact
- validate_artifacts.py
- bootstrap.sh
- install.sh
- smoke-test.sh
- calendar/SOUL.md
- general/SOUL.md
- temporal-contract.md
- runtime/__init__.py
- enum
- enum
- Any
- Path

## God Nodes (most connected - your core abstractions)
1. `_datetime()` - 37 edges
2. `ReferenceRepository` - 32 edges
3. `validate_environment()` - 24 edges
4. `CalendarService` - 24 edges
5. `enum` - 23 edges
6. `ExternalCalendarEvent` - 21 edges
7. `EventReference` - 19 edges
8. `required` - 19 edges
9. `Hermes Secretary Design Requirements Index` - 18 edges
10. `FakeCalendarProvider` - 17 edges

## Surprising Connections (you probably didn't know these)
- `_system_clock()` --references--> `_datetime()`  [EXTRACTED]
  hermes-secretary-design/plugins/secretary_time/service.py → tools/Calendar-agent/calendar_tool/toolset.py
- `required` --extends--> `source_profile_id`  [EXTRACTED]
  hermes-secretary-design/schemas/shared-reference.schema.json → tools/Calendar-agent/schemas/calendar_create_event.json
- `type` --extends--> `boolean`  [EXTRACTED]
  hermes-secretary-design/schemas/audit-event.schema.json → tools/Calendar-agent/schemas/calendar_update_event.json
- `_toolset()` --calls--> `GoogleCalendarProvider`  [INFERRED]
  hermes-secretary-design/plugins/secretary_calendar/__init__.py → tools/Calendar-agent/calendar_adapter/google.py
- `_toolset()` --calls--> `CalendarToolset`  [INFERRED]
  hermes-secretary-design/plugins/secretary_calendar/__init__.py → tools/Calendar-agent/calendar_tool/toolset.py

## Import Cycles
- 2-file cycle: `tools/Calendar-agent/calendar_tool/models.py -> tools/Calendar-agent/calendar_tool/toolset.py -> tools/Calendar-agent/calendar_tool/models.py`
- 2-file cycle: `tools/Calendar-agent/calendar_tool/service.py -> tools/Calendar-agent/calendar_tool/toolset.py -> tools/Calendar-agent/calendar_tool/service.py`
- 3-file cycle: `tools/Calendar-agent/calendar_tool/service.py -> tools/Calendar-agent/shared_reference/repository.py -> tools/Calendar-agent/calendar_tool/toolset.py -> tools/Calendar-agent/calendar_tool/service.py`
- 3-file cycle: `tools/Calendar-agent/calendar_tool/models.py -> tools/Calendar-agent/calendar_tool/toolset.py -> tools/Calendar-agent/calendar_tool/service.py -> tools/Calendar-agent/calendar_tool/models.py`
- 3-file cycle: `tools/Calendar-agent/calendar_tool/service.py -> tools/Calendar-agent/shared_reference/models.py -> tools/Calendar-agent/calendar_tool/toolset.py -> tools/Calendar-agent/calendar_tool/service.py`
- 4-file cycle: `tools/Calendar-agent/calendar_tool/service.py -> tools/Calendar-agent/shared_reference/repository.py -> tools/Calendar-agent/shared_reference/models.py -> tools/Calendar-agent/calendar_tool/toolset.py -> tools/Calendar-agent/calendar_tool/service.py`
- 4-file cycle: `tools/Calendar-agent/calendar_adapter/protocol.py -> tools/Calendar-agent/calendar_tool/models.py -> tools/Calendar-agent/calendar_tool/toolset.py -> tools/Calendar-agent/calendar_tool/service.py -> tools/Calendar-agent/calendar_adapter/protocol.py`

## Hyperedges (group relationships)
- **Single gateway profile runtime flow** — hermes_secretary_design_architecture_architecture_hermes_multiplex_gateway, hermes_secretary_design_architecture_architecture_profile_scoped_agent, hermes_secretary_design_architecture_architecture_invoke_profile, hermes_secretary_design_architecture_architecture_shared_reference_service, hermes_secretary_design_architecture_architecture_cursor_provider_plugin, hermes_secretary_design_architecture_architecture_profile_manager_control_plane [EXTRACTED 1.00]
- **Profiles share typed references** — hermes_secretary_design_hermes_secretary_requirements_v2_3_shared_reference_registry, hermes_secretary_design_architecture_architecture_shared_reference_service, hermes_secretary_design_hermes_secretary_requirements_v2_3_discussion_profile, hermes_secretary_design_hermes_secretary_requirements_v2_3_profile_isolation, hermes_secretary_design_architecture_threat_model_data_classification [EXTRACTED 1.00]
- **Discussion to standard MoA flow** — hermes_secretary_design_hermes_secretary_requirements_v2_3_discussion_profile, hermes_secretary_design_architecture_architecture_invoke_profile, hermes_secretary_design_hermes_secretary_requirements_v2_3_discussion_moa_profile, hermes_secretary_design_hermes_secretary_requirements_v2_3_hermes_standard_moa, hermes_secretary_design_hermes_secretary_requirements_v2_3_evidence_bundle [EXTRACTED 1.00]
- **Common Policy Overlay Applies Across Profiles** — hermes_secretary_design_profiles_common_policy_overlay_policy_overlay, hermes_secretary_design_profiles_researcher_system_prompt_researcher_contract, hermes_secretary_design_profiles_ops_system_prompt_ops_contract, hermes_secretary_design_profiles_mail_system_prompt_mail_contract, hermes_secretary_design_profiles_librarian_system_prompt_librarian_contract, hermes_secretary_design_profiles_briefing_system_prompt_briefing_contract, hermes_secretary_design_profiles_analysis_system_prompt_analysis_contract, hermes_secretary_design_profiles_calendar_system_prompt_calendar_contract, hermes_secretary_design_profiles_general_system_prompt_general_contract, hermes_secretary_design_profiles_discussion_system_prompt_discussion_contract, hermes_secretary_design_profiles_discussion_moa_system_prompt_discussion_moa_contract [EXTRACTED 1.00]
- **Discussion Evidence Pipeline** — hermes_secretary_design_profiles_discussion_system_prompt_discussion_contract, hermes_secretary_design_profiles_researcher_system_prompt_researcher_contract, hermes_secretary_design_profiles_analysis_system_prompt_analysis_contract, hermes_secretary_design_profiles_librarian_system_prompt_librarian_contract, hermes_secretary_design_profiles_discussion_moa_system_prompt_discussion_moa_contract [EXTRACTED 1.00]
- **Briefing Collection and Delivery Pipeline** — hermes_secretary_design_profiles_briefing_system_prompt_briefing_contract, hermes_secretary_design_profiles_briefing_system_prompt_cron_job, hermes_secretary_design_profiles_briefing_system_prompt_shared_reference, hermes_secretary_design_profiles_briefing_system_prompt_delivery_relay [EXTRACTED 1.00]

## Communities (243 total, 24 thin omitted)

### Community 0 - "Security Controls"
Cohesion: 0.00
Nodes (512): AbortArgsSchema, AbortResultSchema, AgentConversationTurnSchema, AgentConversationTurnStructureSchema, AgentService, ApiKeyCredentialsSchema, AppliedAgentChange_ChangeType, AppliedAgentChange_ChangeTypeSchema (+504 more)

### Community 1 - "Security Controls Cluster 1"
Cohesion: 0.11
Nodes (33): AgentRunRequestSchema, ClientHeartbeatSchema, ConversationActionSchema, ConversationStateStructureSchema, KvClientMessageSchema, ModelDetailsSchema, RequestContextResultSchema, RequestContextSchema (+25 more)

### Community 2 - "Schema Contracts"
Cohesion: 0.07
Nodes (27): const, const, maximum, minimum, type, additionalProperties, properties, required (+19 more)

### Community 3 - "properties"
Cohesion: 0.13
Nodes (15): type, format, type, type, calendar_id, end_at_snapshot, event_id, start_at_snapshot (+7 more)

### Community 4 - "Validation Tests"
Cohesion: 0.14
Nodes (8): canonicalize(), DETACHED_KINDS, fingerprintHistory(), PendingRunError, PendingRunLedger, TERMINAL_STATES, createPendingRun(), fakeCursorStream()

### Community 5 - "Profile Policies Cluster 5"
Cohesion: 0.10
Nodes (24): items, type, items, type, items, type, items, type (+16 more)

### Community 6 - "properties"
Cohesion: 0.12
Nodes (18): $ref, additionalProperties, type, additionalProperties, minProperties, propertyNames, type, additionalProperties (+10 more)

### Community 7 - "Validation Tests Cluster 7"
Cohesion: 0.11
Nodes (9): AgentClientMessageSchema, AgentServerMessageSchema, bridgeOptions(), clientMessage(), fakeCatalog(), FakeResponse, interaction(), serverMessage() (+1 more)

### Community 8 - "Profile Policies Cluster 8"
Cohesion: 0.09
Nodes (23): enum, BINDING_CHANGE, CHANNEL_CHANGE, CONFIG_APPLY, CONFIG_PREVIEW, CONFIG_ROLLBACK, CRON_CHANGE, GATEWAY_RESTART (+15 more)

### Community 9 - "Schema Contracts Cluster 9"
Cohesion: 0.09
Nodes (21): @bufbuild/buf, @bufbuild/protobuf, @bufbuild/protoc-gen-es, esbuild, dependencies, @bufbuild/protobuf, devDependencies, @bufbuild/buf (+13 more)

### Community 10 - "properties"
Cohesion: 0.10
Nodes (21): $ref, maximum, minimum, type, maximum, minimum, type, maximum (+13 more)

### Community 11 - "Calendar Agent Tools Design"
Cohesion: 0.17
Nodes (11): Agent-facing operations, Boundary with MCP, Calendar Agent Tools Design, Goal, Mutation workflow, Non-goals, Retention, Scope and placement (+3 more)

### Community 12 - "Cursor Runtime"
Cohesion: 0.26
Nodes (5): CursorRunSession, deferred(), errorWithCode(), messageText(), rootPromptEntry()

### Community 13 - "Validation Tests Cluster 13"
Cohesion: 0.18
Nodes (17): _cursor_profile(), _direct_env(), FakeProcess, _load_plugin_module(), Path, Behavioral contract tests for the Hermes Cursor direct provider plugin., Import the plugin against a minimal Hermes provider registry stub., test_cli_autostart_accepts_cursor_api_key_file() (+9 more)

### Community 14 - "Cursor Provider Plugin"
Cohesion: 0.13
Nodes (19): Hermes Secretary Design Api Cursor Direct Provider Openapi, ChatCompletionRequest schema, cursorDirectHealth, Health schema, listCursorDirectModels, streamCursorDirectChat, Cursor AgentService, Cursor Provider Plugin (+11 more)

### Community 15 - "Cursor Runtime Cluster 15"
Cohesion: 0.18
Nodes (17): ExecClientMessageSchema, McpToolDefinitionSchema, advertisedTools(), buildMcpToolDefinitions(), CursorToolBridgeError, decodeMcpValue(), descriptor(), encodeHermesResult() (+9 more)

### Community 16 - "required"
Cohesion: 0.11
Nodes (18): classification, state, required, created_at, display_label, external_resource_id, external_system, last_operation_at (+10 more)

### Community 17 - "Hermes Secretary Design Requirements Index"
Cohesion: 0.15
Nodes (17): AR-04 credential and lifecycle, Append-only Audit Record, Profile Credential Scope, Logical Profile Isolation, Control Plane Audit, MoA-only Profile Policy, Typed Management Tools EXT-05–09, Hermes Secretary Design Requirements Index (+9 more)

### Community 18 - "API Contracts Cluster 18"
Cohesion: 0.20
Nodes (16): _bundle_build_id(), _bundle_path(), CursorDirectProfile, _direct_runtime_autostart_requested(), _direct_runtime_health_status(), _direct_runtime_is_healthy(), _dotenv_value(), _hydrate_runtime_env() (+8 more)

### Community 19 - "Validation Tests Cluster 19"
Cohesion: 0.16
Nodes (9): GetUsableModelsRequestSchema, GetUsableModelsResponseSchema, buildCatalog(), CursorModelCatalog, CursorModelError, modelBindingSha256(), slugify(), waitFor() (+1 more)

### Community 20 - "type"
Cohesion: 0.14
Nodes (17): type, pattern, type, minimum, type, null, string, additionalProperties (+9 more)

### Community 21 - "Schema Contracts Cluster 21"
Cohesion: 0.11
Nodes (18): oneOf, cancelled, oneOf, error, output, run_id, status, success (+10 more)

### Community 22 - "Profile Policies Cluster 22"
Cohesion: 0.11
Nodes (18): pattern, type, minLength, type, properties, null, string, evidence_ref (+10 more)

### Community 24 - "Cursor Runtime Cluster 24"
Cohesion: 0.23
Nodes (3): continuationFrom(), CursorBridgeServer, localKeyMatches()

### Community 25 - "Schema Contracts Cluster 25"
Cohesion: 0.12
Nodes (16): pattern, type, const, format, type, properties, action, event_id (+8 more)

### Community 26 - "API Contracts Cluster 26"
Cohesion: 0.21
Nodes (15): Hermes Secretary Design Api Control Plane Openapi, applyConfigPlan, ConfigCandidate schema, createProfileDraft, getProfile, listProfiles, planConfigApply, ProfileSummary schema (+7 more)

### Community 27 - "Profile Policies Cluster 27"
Cohesion: 0.13
Nodes (15): $ref, $ref, $ref, $ref, const, properties, agreements, decisive_criteria (+7 more)

### Community 28 - "enum"
Cohesion: 0.22
Nodes (9): properties, minLength, type, id, type, enum, profile, system (+1 more)

### Community 29 - "Schema Contracts Cluster 29"
Cohesion: 0.13
Nodes (15): minLength, type, minLength, type, properties, null, string, claim (+7 more)

### Community 30 - "required"
Cohesion: 0.17
Nodes (12): moaPolicy, additionalProperties, required, type, aggregator_alias, max_reference_models, max_turn_seconds, min_reference_models (+4 more)

### Community 31 - "Cursor Runtime Cluster 31"
Cohesion: 0.21
Nodes (4): CursorConnectClient, CursorConnectError, ConnectEnvelopeDecoder, encodeConnectEnvelope()

### Community 33 - "Profile Policies Cluster 33"
Cohesion: 0.14
Nodes (14): aggregator_alias, evidence_bundle_hash, model_policy, reference_model_aliases, run_id, required, agreements, confidence (+6 more)

### Community 34 - "properties"
Cohesion: 0.17
Nodes (12): minItems, type, uniqueItems, type, type, properties, allowed_classifications, certification_scope (+4 more)

### Community 35 - "Schema Contracts Cluster 35"
Cohesion: 0.22
Nodes (14): properties, enum, enum, enum, allow, deny, CONFIDENTIAL, effect (+6 more)

### Community 36 - "Schema Contracts Cluster 36"
Cohesion: 0.16
Nodes (14): items, type, items, type, items, additionalProperties, required, id (+6 more)

### Community 37 - "Schema Contracts Cluster 37"
Cohesion: 0.14
Nodes (14): properties, pattern, type, pattern, type, pattern, type, const (+6 more)

### Community 38 - "Schema Contracts Cluster 38"
Cohesion: 0.14
Nodes (14): type, properties, pattern, type, type, artifact_id, content_hash, mime_type (+6 more)

### Community 39 - "Security Controls Cluster 39"
Cohesion: 0.18
Nodes (13): Fail-closed Route Guard, Profile Route, Hermes Secretary Design Extensions Extensions, Attachment Relay, Config Validator / Renderer, Hermes Standard Cron Engine, Discussion Activation Policy, EXT-04 Fail-closed Route Guard (+5 more)

### Community 40 - "$defs"
Cohesion: 0.12
Nodes (16): pattern, type, enum, $defs, aliasName, classification, profilePolicy, CONFIDENTIAL (+8 more)

### Community 41 - "properties"
Cohesion: 0.13
Nodes (15): $ref, type, enum, oneOf, disabled, properties, default_alias, fallback_audit_required (+7 more)

### Community 42 - "Profile Policies Cluster 42"
Cohesion: 0.15
Nodes (13): oneOf, type, type, properties, type, type, approval_required, destination_source (+5 more)

### Community 43 - "Cursor Runtime Cluster 43"
Cohesion: 0.15
Nodes (13): $ref, additionalProperties, properties, required, type, $ref, cursor, data_policy (+5 more)

### Community 44 - "Validation Tests Cluster 44"
Cohesion: 0.42
Nodes (12): AcceptanceFailure, _json_request(), main(), Any, Path, RuntimeError, _read_diagnostics(), _read_dotenv() (+4 more)

### Community 45 - "Hermes Secretary Design Architecture Architecture"
Cohesion: 0.11
Nodes (27): Hermes Secretary Design Architecture Architecture, Hermes Multiplex Gateway, invoke_profile Plugin, Profile-scoped Agent, Shared API Listener, Shared Reference Service, Single Discord Bot, EXT-01 invoke_profile (+19 more)

### Community 46 - "required"
Cohesion: 0.17
Nodes (12): event_id, event_version, occurred_at, request_id, required, action, actor, config_hash (+4 more)

### Community 47 - "Profile Policies Cluster 47"
Cohesion: 0.17
Nodes (12): classification, evidence_bundle_hash, model_policy, required, assumptions, candidate_options, constraints, evidence_items (+4 more)

### Community 48 - "test_runtime_foundation.py"
Cohesion: 0.08
Nodes (64): _handle_invoke_profile(), Any, register(), main(), _model_block(), normalize_model_provider(), parse_custom_providers(), Any (+56 more)

### Community 49 - "reference_model_aliases"
Cohesion: 0.17
Nodes (12): items, $ref, reference_model_aliases, scheduled_fallback_chain, items, maxItems, minItems, type (+4 more)

### Community 50 - "Profile Policies Cluster 50"
Cohesion: 0.17
Nodes (11): additionalProperties, $id, schema_version, required, $schema, title, type, data_policy (+3 more)

### Community 51 - "Schema Contracts Cluster 51"
Cohesion: 0.17
Nodes (12): items, type, uniqueItems, items, type, uniqueItems, items, type (+4 more)

### Community 52 - "capabilities"
Cohesion: 0.29
Nodes (7): items, minItems, type, uniqueItems, pattern, type, capabilities

### Community 53 - "properties"
Cohesion: 0.18
Nodes (11): oneOf, $ref, pattern, type, properties, api_profile, default_classification, hermes_profile (+3 more)

### Community 54 - "Schema Contracts Cluster 54"
Cohesion: 0.23
Nodes (12): type, type, null, string, decision_record_id, draft_id, source_thread_id, thread_id (+4 more)

### Community 55 - "enum"
Cohesion: 0.29
Nodes (7): ACTIVE, state, enum, DELETED, STALE, UNAVAILABLE, UNKNOWN

### Community 56 - "Hermes Secretary Design Architecture Threat Model"
Cohesion: 0.14
Nodes (17): Hermes Secretary Design Architecture Threat Model, Data Classification, Evidence Bundle, Loopback Network Boundary, SSRF and Path-Injection Defense, Tool Registry / Route Guard, Typed Sidecar / MCP, Hermes tool boundary (+9 more)

### Community 57 - "Profile Policies Cluster 57"
Cohesion: 0.18
Nodes (11): additionalProperties, $ref, type, additionalProperties, minProperties, type, properties, profile_permissions (+3 more)

### Community 58 - "Schema Contracts Cluster 58"
Cohesion: 0.18
Nodes (11): enum, mode, session_mode, task, properties, const, maxLength, minLength (+3 more)

### Community 59 - "Schema Contracts Cluster 59"
Cohesion: 0.18
Nodes (11): const, additionalProperties, properties, required, type, commit, hermes, version (+3 more)

### Community 60 - "enum"
Cohesion: 0.18
Nodes (11): DISABLED, enum, moa_recursion, enum, ACTIVE, ARCHIVED, CONFIGURING, CREATING (+3 more)

### Community 61 - "Profile Policies Cluster 61"
Cohesion: 0.18
Nodes (11): event_id, event_version, occurred_at, profile_id, request_id, run_id, required, event_type (+3 more)

### Community 62 - "Profile Policies Cluster 62"
Cohesion: 0.36
Nodes (10): Hermes Secretary Design Hermes Secretary Requirements V2 3, Config-driven Control Plane, discussion_moa Profile, Discussion Profile, Fixed Evidence Bundle, Fail-closed routing, Hermes standard MoA, Profile-scoped separation (+2 more)

### Community 63 - "Schema Contracts Cluster 63"
Cohesion: 0.20
Nodes (10): minLength, pattern, type, reference_model_aliases, items, maxItems, minItems, type (+2 more)

### Community 64 - "Schema Contracts Cluster 64"
Cohesion: 0.22
Nodes (10): pattern, type, reference_ids, references, items, maxItems, type, uniqueItems (+2 more)

### Community 65 - "properties"
Cohesion: 0.14
Nodes (14): $ref, type, enum, const, properties, allowed_model_providers, enabled, exposure (+6 more)

### Community 66 - "required"
Cohesion: 0.20
Nodes (10): required, allowed_model_providers, default_classification, enabled, exposure, invocation_mode, max_concurrency, session_mode (+2 more)

### Community 67 - "shared-reference.schema.json"
Cohesion: 0.33
Nodes (5): additionalProperties, $id, $schema, title, type

### Community 68 - "properties"
Cohesion: 0.29
Nodes (7): type, properties, recipient_labels, subject_snapshot, items, type, type

### Community 69 - "Validation Tests Cluster 69"
Cohesion: 0.20
Nodes (6): Break caught: an installed plugin needs npm or an unpinned protocol download., Break caught: the bridge imports a filesystem or subprocess executor., Break caught: a mutable Node or code-generation dependency enters the bundle., test_cursor_direct_runtime_never_executes_model_requested_tools(), test_cursor_direct_runtime_pins_build_dependencies(), test_cursor_protocol_and_install_bundle_are_checked_in()

### Community 70 - "API Contracts Cluster 70"
Cohesion: 0.31
Nodes (9): Hermes Secretary Design Api Shared Reference Openapi, createSharedReference, describeSharedReference, registerEvidenceBundle, resolveSharedReference, updateSharedReferenceState, Evidence Bundle Contract, EXT-12 Shared Reference Service (+1 more)

### Community 72 - "Profile Policies Cluster 72"
Cohesion: 0.22
Nodes (8): additionalProperties, $defs, stringList, $id, $schema, type, title, type

### Community 73 - "Schema Contracts Cluster 73"
Cohesion: 0.22
Nodes (9): const, minLength, type, decision_owner, goal, question, properties, minLength (+1 more)

### Community 74 - "Profile Policies Cluster 74"
Cohesion: 0.22
Nodes (9): items, type, additionalProperties, required, evidence_items, claim, content, source_label (+1 more)

### Community 75 - "Profile Policies Cluster 75"
Cohesion: 0.22
Nodes (9): enum, tool_install_policy, additionalProperties, minProperties, type, approval_required, auto, conditional (+1 more)

### Community 76 - "Schema Contracts Cluster 76"
Cohesion: 0.22
Nodes (9): oneOf, type, properties, error, facts, status, summary_ja, minLength (+1 more)

### Community 77 - "Profile Policies Cluster 77"
Cohesion: 0.22
Nodes (9): items, type, uniqueItems, pattern, type, evidence_refs, warnings, items (+1 more)

### Community 78 - "Profile Policies Cluster 78"
Cohesion: 0.22
Nodes (9): properties, const, const, const, base_url, health_path, profile_prefix_template, run_path (+1 more)

### Community 79 - "required"
Cohesion: 0.22
Nodes (9): additionalProperties, required, type, binding, chat_id, guild_id, name, platform (+1 more)

### Community 80 - "Profile Policies Cluster 80"
Cohesion: 0.22
Nodes (9): capabilities, required, allowed_callers, allowed_targets, api_profile, discord_bindings, display_name, hermes_profile (+1 more)

### Community 81 - "Profile Policies Cluster 81"
Cohesion: 0.22
Nodes (9): const, pattern, type, properties, event_version, profile_id, run_id, minLength (+1 more)

### Community 82 - "required"
Cohesion: 0.22
Nodes (9): additionalProperties, required, type, artifactDetail, artifact_id, content_hash, mime_type, size_bytes (+1 more)

### Community 83 - "Schema Contracts Cluster 83"
Cohesion: 0.22
Nodes (9): oneOf, properties, detail, reference_id, registered_at, pattern, type, format (+1 more)

### Community 84 - "Profile Policies Cluster 84"
Cohesion: 0.22
Nodes (9): resource_type, enum, ARTIFACT, CALENDAR_EVENT, DECISION_RECORD, DISCUSSION_WORKING_ARTIFACT, GMAIL_DRAFT, GMAIL_THREAD (+1 more)

### Community 85 - "Validation Tests Cluster 85"
Cohesion: 0.44
Nodes (8): CanaryFailure, _json_request(), main(), Any, Path, RuntimeError, run_canary(), _stream_chat()

### Community 86 - "Schema Contracts Cluster 86"
Cohesion: 0.25
Nodes (8): enum, ALLOW, CANCELLED, DENY, SUCCESS, decision, FAILURE, REQUIRE_APPROVAL

### Community 87 - "Schema Contracts Cluster 87"
Cohesion: 0.25
Nodes (8): items, type, uniqueItems, enum, capabilities, text, tools, vision

### Community 88 - "Profile Policies Cluster 88"
Cohesion: 0.25
Nodes (8): additionalProperties, type, $defs, classificationPolicy, permission, additionalProperties, anyOf, type

### Community 89 - "Profile Policies Cluster 89"
Cohesion: 0.25
Nodes (8): status, required, actions, artifacts, evidence_refs, facts, summary_ja, warnings

### Community 90 - "API Contracts Cluster 90"
Cohesion: 0.25
Nodes (8): additionalProperties, required, type, api, base_url, health_path, profile_prefix_template, run_path

### Community 91 - "Profile Policies Cluster 91"
Cohesion: 0.25
Nodes (8): $defs, classification, profile, profileDefaults, additionalProperties, type, additionalProperties, type

### Community 92 - "Profile Policies Cluster 92"
Cohesion: 0.25
Nodes (8): $ref, properties, profile_defaults, registry_version, schema_version, const, pattern, type

### Community 93 - "Schema Contracts Cluster 93"
Cohesion: 0.25
Nodes (8): enum, last_operation_type, CAPTURE, CREATE, DELETE, REFERENCE, SEND, UPDATE

### Community 94 - "Profile Policies Cluster 94"
Cohesion: 0.29
Nodes (7): Discussion Agent, Minority Views, Reversibility, Discussion Profile Operating Contract, Discussion Modes, Evidence Workflow, Immutable Evidence Bundle

### Community 95 - "Schema Contracts Cluster 95"
Cohesion: 0.29
Nodes (7): question_frame, additionalProperties, required, type, decision_owner, goal, question

### Community 96 - "Schema Contracts Cluster 96"
Cohesion: 0.29
Nodes (7): $defs, request, result, additionalProperties, type, additionalProperties, type

### Community 97 - "Schema Contracts Cluster 97"
Cohesion: 0.29
Nodes (7): error, run_id, status, success, required, output, references

### Community 98 - "Schema Contracts Cluster 98"
Cohesion: 0.29
Nodes (7): error, enum, denied, needs_approval, needs_clarification, ok, partial

### Community 99 - "Profile Policies Cluster 99"
Cohesion: 0.29
Nodes (7): $ref, additionalProperties, minProperties, propertyNames, type, profiles, $ref

### Community 100 - "API Contracts Cluster 100"
Cohesion: 0.29
Nodes (7): schema_version, required, api, hermes, profile_defaults, profiles, registry_version

### Community 101 - "Schema Contracts Cluster 101"
Cohesion: 0.29
Nodes (7): enum, event_type, hermes.approval, hermes.cancel, hermes.error, hermes.run.lifecycle, hermes.tool.progress

### Community 102 - "required"
Cohesion: 0.20
Nodes (10): discussionDetail, additionalProperties, required, type, decision_record_id, decision_state, discussion_id, discussion_mode (+2 more)

### Community 103 - "Validation Tests Cluster 103"
Cohesion: 0.29
Nodes (6): Break caught: shipping loose documents without an implementation index., Break caught: enabling a profile without its identity or operating contract., Break caught: documenting an interface without a consumable schema., test_every_initial_profile_has_prompt_layers(), test_machine_contracts_are_present(), test_package_exposes_implementation_entrypoints()

### Community 104 - "Validation Tests Cluster 104"
Cohesion: 0.48
Nodes (6): clone_design(), CompletedProcess, Path, Break caught: two active profiles claim the same Discord route., run_validator(), test_validator_rejects_same_specificity_route_collision()

### Community 105 - "Validation Tests Cluster 105"
Cohesion: 0.48
Nodes (6): clone_design(), CompletedProcess, Path, Break caught: a deploy key is copied into versioned model configuration., run_validator(), test_validator_rejects_secret_material_in_configuration()

### Community 106 - "Profile Policies Cluster 106"
Cohesion: 0.33
Nodes (6): Briefing Agent, Stale Information Disclosure, Briefing Profile Operating Contract, Cron Job, Delivery Relay, Shared Reference

### Community 107 - "Profile Policies Cluster 107"
Cohesion: 0.33
Nodes (6): Calendar Agent, Temporal Precision, Calendar Approval Policy, Asia/Tokyo Timezone, Calendar Profile Operating Contract, Google Calendar

### Community 108 - "Profile Policies Cluster 108"
Cohesion: 0.33
Nodes (6): Discussion MoA, Evidence-Bundle Evaluation, Aggregated Discussion Result, Discussion MoA Operating Contract, Evidence Bundle, Hermes Standard MoA

### Community 109 - "Profile Policies Cluster 109"
Cohesion: 0.33
Nodes (6): General Agent, User-Centered Delegation, Specialist Delegation Procedure, General Profile Operating Contract, invoke_profile Delegation, Shared Reference Resolution

### Community 110 - "Profile Policies Cluster 110"
Cohesion: 0.33
Nodes (6): Librarian Agent, Knowledge Provenance, Librarian Profile Operating Contract, Note Reference, Obsidian Vault, Pull and Check Transaction

### Community 111 - "Profile Policies Cluster 111"
Cohesion: 0.33
Nodes (6): Mail Agent, Recipient Safety, Draft and Send Workflow, Gmail Mail Operations, Hermes Approval Event, Mail Profile Operating Contract

### Community 112 - "enum"
Cohesion: 0.40
Nodes (5): enum, ARCHIVED, decision_state, DECIDED, OPEN

### Community 113 - "Profile Policies Cluster 113"
Cohesion: 0.33
Nodes (5): additionalProperties, $id, $schema, title, type

### Community 114 - "Schema Contracts Cluster 114"
Cohesion: 0.33
Nodes (6): enum, CONFIDENTIAL, INTERNAL, PUBLIC, RESTRICTED, classification

### Community 115 - "providers"
Cohesion: 0.15
Nodes (15): type, modelProviderId, cursor, opencodex, enum, type, cursor, opencodex (+7 more)

### Community 116 - "audit-event.schema.json"
Cohesion: 0.33
Nodes (5): additionalProperties, $id, $schema, title, type

### Community 117 - "Schema Contracts Cluster 117"
Cohesion: 0.40
Nodes (6): required, enum, CONFIDENTIAL, INTERNAL, PUBLIC, RESTRICTED

### Community 118 - "Profile Policies Cluster 118"
Cohesion: 0.33
Nodes (5): $id, oneOf, $schema, title, type

### Community 119 - "Profile Policies Cluster 119"
Cohesion: 0.33
Nodes (6): profile_id, session_mode, required, mode, reference_ids, task

### Community 120 - "Profile Policies Cluster 120"
Cohesion: 0.33
Nodes (5): additionalProperties, $id, $schema, title, type

### Community 121 - "Profile Policies Cluster 121"
Cohesion: 0.33
Nodes (5): additionalProperties, $id, $schema, title, type

### Community 122 - "Cursor Runtime Cluster 122"
Cohesion: 0.33
Nodes (5): additionalProperties, $id, $schema, title, type

### Community 123 - "Schema Contracts Cluster 123"
Cohesion: 0.33
Nodes (6): enum, CONFIDENTIAL, INTERNAL, PUBLIC, RESTRICTED, classification

### Community 124 - "Profile Policies Cluster 124"
Cohesion: 0.33
Nodes (6): type, properties, discussion_id, discussion_mode, question_snapshot, type

### Community 125 - "Schema Contracts Cluster 125"
Cohesion: 0.33
Nodes (6): enum, challenge, compare, decide, explore, retrospective

### Community 126 - "Validation Tests Cluster 126"
Cohesion: 0.47
Nodes (5): _load_acceptance_module(), Path, test_grok_probe_has_no_empty_response_escape_hatch(), test_installer_never_stops_a_near_match_legacy_process(), test_installer_rolls_back_plugin_legacy_artifacts_and_env()

### Community 127 - "Validation Tests Cluster 127"
Cohesion: 0.40
Nodes (5): _external_refs(), Break caught: a design index points to a missing local deliverable., Break caught: an OpenAPI contract references a missing JSON Schema., test_markdown_local_links_resolve(), test_openapi_external_schema_refs_resolve()

### Community 128 - "test_validator_model_policy.py"
Cohesion: 0.16
Nodes (15): Path, Break caught: models.yml providers gains a third provider entry., Break caught: a direct Cursor alias gains confidential access without certificat, Break caught: models.schema.json still permits arbitrary provider property names, Break caught: profiles.schema.json still allows arbitrary provider ids or extras, Break caught: the provider stops delegating tool execution to Hermes., Break caught: allowed_model_providers gains a third provider beyond cursor/openc, Break caught: a single profile overrides allowed providers with a third entry. (+7 more)

### Community 129 - "Implementation Details"
Cohesion: 0.40
Nodes (4): actual, bytes, header, root

### Community 131 - "Profile Policies Cluster 131"
Cohesion: 0.40
Nodes (5): Analysis Agent, Workspace Boundary, Analysis Profile Operating Contract, Artifact Store, Hermes Code Execution

### Community 132 - "Profile Policies Cluster 132"
Cohesion: 0.40
Nodes (5): Authorization Boundary, Data Classification, Instruction Hierarchy, Profile Result Output Contract, Hermes Secretary Common Policy Overlay

### Community 133 - "Profile Policies Cluster 133"
Cohesion: 0.40
Nodes (5): Observed-Fact Operational Discipline, Ops Agent, Health Metrics and Sanitized Logs, Ops Profile Operating Contract, Supervisor Request

### Community 134 - "Profile Policies Cluster 134"
Cohesion: 0.40
Nodes (5): Read-only Primary-Source Researcher, Researcher Agent, Evidence Provenance, Research Artifact, Researcher Profile Operating Contract

### Community 135 - "Profile Policies Cluster 135"
Cohesion: 0.40
Nodes (5): pattern, not, pattern, type, profile_id

### Community 136 - "Schema Contracts Cluster 136"
Cohesion: 0.40
Nodes (5): enum, CONFIDENTIAL, INTERNAL, PUBLIC, RESTRICTED

### Community 137 - "Profile Policies Cluster 137"
Cohesion: 0.40
Nodes (5): profileId, pattern, not, pattern, type

### Community 138 - "$defs"
Cohesion: 0.17
Nodes (12): $defs, mailDetail, scheduleDetail, thread_id, additionalProperties, required, type, additionalProperties (+4 more)

### Community 139 - "Validation Tests Cluster 139"
Cohesion: 0.40
Nodes (4): Break caught: a v2.1 replacement path silently returns to the design., Break caught: an extension is omitted or receives an untracked identifier., test_all_sixteen_extensions_are_uniquely_designed(), test_deprecated_architectures_remain_explicit_non_goals()

### Community 140 - "Validation Tests Cluster 140"
Cohesion: 0.60
Nodes (3): _spec(), test_request_model_is_a_readable_versioned_alias(), test_streaming_and_session_correlation_are_explicit()

### Community 141 - "test_profile_behavior_cases.py"
Cohesion: 0.40
Nodes (4): Break caught: a prompt ships without representative positive and negative evals., Break caught: an MoA eval normalizes access to a business or retrieval tool., test_each_profile_has_positive_and_boundary_behavior_cases(), test_moa_behavior_cases_never_authorize_external_tools()

### Community 142 - "Validation Tests Cluster 142"
Cohesion: 0.40
Nodes (4): Break caught: caller identity or endpoint becomes model-controlled input., Break caught: runtime components exchange prose-only, divergent payloads., test_profile_invocation_does_not_accept_trusted_transport_fields(), test_runtime_boundaries_have_dedicated_schemas()

### Community 143 - "Validation Tests Cluster 143"
Cohesion: 0.40
Nodes (4): Break caught: a v2.3 functional requirement has no design or verification owner., Break caught: security or acceptance groups disappear from release gates., test_traceability_index_covers_every_functional_requirement(), test_traceability_index_covers_nonfunctional_and_acceptance_groups()

### Community 145 - "Implementation Details Cluster 145"
Cohesion: 0.50
Nodes (3): outfile, rebuilt, root

### Community 146 - "Implementation Details Cluster 146"
Cohesion: 0.50
Nodes (4): Ephemeral Invocation Contract, Invalid Invocation Context, Invocation Context, Registry Snapshot

### Community 147 - "Schema Contracts Cluster 147"
Cohesion: 0.50
Nodes (4): maximum, minimum, type, confidence

### Community 148 - "Schema Contracts Cluster 148"
Cohesion: 0.50
Nodes (4): maxLength, minLength, type, display_name

### Community 149 - "models.schema.json"
Cohesion: 0.17
Nodes (11): additionalProperties, $id, schema_version, required, $schema, title, type, moa_policies (+3 more)

### Community 150 - "Schema Contracts Cluster 150"
Cohesion: 0.50
Nodes (4): maximum, minimum, type, max_concurrency

### Community 151 - "Schema Contracts Cluster 151"
Cohesion: 0.50
Nodes (4): timeout_seconds, maximum, minimum, type

### Community 152 - "Schema Contracts Cluster 152"
Cohesion: 0.50
Nodes (4): description, maxProperties, type, payload

### Community 153 - "Schema Contracts Cluster 153"
Cohesion: 0.50
Nodes (4): maxLength, minLength, type, display_label

### Community 155 - "Validation Tests Cluster 155"
Cohesion: 0.50
Nodes (3): Path, Process-boundary checks for the executable Cursor direct bundle., test_bundle_rejects_non_loopback_before_network_access()

### Community 157 - "Schema Contracts Cluster 157"
Cohesion: 0.67
Nodes (3): pattern, type, aggregator_alias

### Community 158 - "Profile Policies Cluster 158"
Cohesion: 0.67
Nodes (3): pattern, type, evidence_bundle_hash

### Community 159 - "Schema Contracts Cluster 159"
Cohesion: 0.67
Nodes (3): recommendation, minLength, type

### Community 160 - "Schema Contracts Cluster 160"
Cohesion: 0.67
Nodes (3): run_id, minLength, type

### Community 161 - "Profile Policies Cluster 161"
Cohesion: 0.67
Nodes (3): pattern, type, evidence_bundle_hash

### Community 162 - "Schema Contracts Cluster 162"
Cohesion: 0.67
Nodes (3): pattern, type, media_type

### Community 163 - "Schema Contracts Cluster 163"
Cohesion: 0.67
Nodes (3): minLength, type, event_id

### Community 164 - "Schema Contracts Cluster 164"
Cohesion: 0.67
Nodes (3): minLength, type, invocation_id

### Community 165 - "Schema Contracts Cluster 165"
Cohesion: 0.67
Nodes (3): format, type, occurred_at

### Community 166 - "Schema Contracts Cluster 166"
Cohesion: 0.67
Nodes (3): request_id, minLength, type

### Community 167 - "Schema Contracts Cluster 167"
Cohesion: 0.67
Nodes (3): sequence, minimum, type

### Community 168 - "Schema Contracts Cluster 168"
Cohesion: 0.67
Nodes (3): format, type, created_at

### Community 169 - "Schema Contracts Cluster 169"
Cohesion: 0.67
Nodes (3): minLength, type, external_resource_id

### Community 170 - "Schema Contracts Cluster 170"
Cohesion: 0.67
Nodes (3): pattern, type, external_system

### Community 171 - "Schema Contracts Cluster 171"
Cohesion: 0.67
Nodes (3): format, type, last_operation_at

### Community 172 - "Schema Contracts Cluster 172"
Cohesion: 0.67
Nodes (3): minLength, type, owner_user_id

### Community 173 - "Schema Contracts Cluster 173"
Cohesion: 0.67
Nodes (3): source_channel_id, minLength, type

### Community 174 - "Schema Contracts Cluster 174"
Cohesion: 0.67
Nodes (3): source_message_id, minLength, type

### Community 175 - "Profile Policies Cluster 175"
Cohesion: 0.67
Nodes (3): source_profile_id, pattern, type

### Community 176 - "Schema Contracts Cluster 176"
Cohesion: 0.67
Nodes (3): source_session_id, minLength, type

### Community 177 - "Schema Contracts Cluster 177"
Cohesion: 0.67
Nodes (3): updated_at, format, type

### Community 205 - "ExternalCalendarEvent"
Cohesion: 0.16
Nodes (12): Protocol, FakeCalendarProvider, Deterministic provider used by contract tests and local development., Provider adapter boundary for calendar operations., CalendarProvider, ExternalCalendarEvent, ProviderOutcomeUnknown, The provider result is unknown; the operation must be reconciled. (+4 more)

### Community 206 - "google.py"
Cohesion: 0.10
Nodes (29): CalendarService, EventDraft, EventPatch, ExternalCalendarEvent, _handle(), _owner_id(), Any, register() (+21 more)

### Community 207 - "calendar_update_event.json"
Cohesion: 0.07
Nodes (35): boolean, patch, additionalProperties, format, type, $id, type, null (+27 more)

### Community 208 - "ReferenceRepository"
Cohesion: 0.11
Nodes (16): Row, calculate_purge_at(), Return event-end plus two *local calendar days* in the event timezone., Local searchable references owned by the Calendar Agent., EventReference, OperationRecord, Minimal local reference used to search and reconcile external events., ReferencePage (+8 more)

### Community 209 - "properties"
Cohesion: 0.06
Nodes (31): minLength, type, format, type, default, type, default, type (+23 more)

### Community 210 - "calendar_list_events.json"
Cohesion: 0.09
Nodes (24): additionalProperties, type, $id, null, owner_user_id, string, minLength, type (+16 more)

### Community 211 - "CalendarService"
Cohesion: 0.33
Nodes (5): CalendarCandidate, Any, ToolResult, CalendarService, Composite Calendar tool service.      Each write owns both provider coordination

### Community 212 - "calendar_delete_event.json"
Cohesion: 0.10
Nodes (19): additionalProperties, $id, null, owner_user_id, reference_id, string, type, minLength (+11 more)

### Community 213 - "calendar_get_event.json"
Cohesion: 0.12
Nodes (18): additionalProperties, type, $id, null, owner_user_id, string, oneOf, minLength (+10 more)

### Community 214 - "_datetime"
Cohesion: 0.26
Nodes (12): _datetime(), purge_expired(), Remove expired searchable references while preserving recurring parents., main(), Path, Run one idempotent retention sweep for a Calendar Agent database., run_once(), _load_agent_modules() (+4 more)

### Community 215 - "required"
Cohesion: 0.17
Nodes (13): event_id, required, calendar_id, end_at, end_at_snapshot, source_profile_id, start_at, start_at_snapshot (+5 more)

### Community 216 - "Global Constraints"
Cohesion: 0.22
Nodes (8): Calendar Agent Tools and System Prompt Implementation Plan, Global Constraints, Plan self-review, Task 1: Add failing contracts for Calendar Prompt and Tool behavior, Task 2: Implement shared-reference persistence and retention, Task 3: Implement Calendar provider boundary and composite domain service, Task 4: Redesign Calendar System Prompt and behavior cases, Task 5: Add MCP-facing launcher, documentation, and repository validation

### Community 217 - "actor"
Cohesion: 0.33
Nodes (6): additionalProperties, required, type, id, type, actor

### Community 218 - "CurrentDateTimeService"
Cohesion: 0.14
Nodes (13): _require_aware(), Shared, side-effect-free time primitives for every Hermes Profile., CurrentDateTimeService, ZoneInfo, Return a trusted, timezone-aware temporal anchor for an agent turn., _system_clock(), Compatibility import path for the shared Hermes time service., Compatibility module for the shared Hermes time service. (+5 more)

### Community 219 - "test_calendar_domain.py"
Cohesion: 0.73
Nodes (5): _load_domain_modules(), _service(), test_ambiguous_list_returns_candidates_without_mutation(), test_create_is_idempotent_and_commits_reference_once(), test_provider_uncertainty_is_not_reported_as_success()

### Community 220 - "Calendar Agent tools"
Cohesion: 0.40
Nodes (4): Calendar Agent tools, Layout, Local verification, Operation semantics

### Community 224 - "required"
Cohesion: 0.22
Nodes (9): modelAlias, capabilities, additionalProperties, required, type, allowed_classifications, certified, provider_id (+1 more)

### Community 225 - "CurrentDateTimeService"
Cohesion: 0.24
Nodes (7): _handle_current_datetime(), Hermes plugin exposing the shared current date/time tool to every Profile., register(), CurrentDateTimeService, Self-contained time service shipped with the Hermes plugin., Return an explicit, timezone-aware current-time snapshot., _system_clock()

### Community 226 - "oci/README.md"
Cohesion: 0.10
Nodes (19): Calendar reference retention, CURSOR_API_KEY_FILE=/etc/hermes-secrets/cursor-api.key を設定, Cursor Direct（必須）, Cursor Direct（必須）— 値は /etc/hermes-secrets に置く, Discord からの確認, gateway.env に HERMES_MODEL, HERMES_MODEL_PROVIDER=cursor または opencodex,, HERMES_CURSOR_DIRECT_KEY_FILE=/etc/hermes-secrets/cursor-direct.key,, install.sh changes this to root:hermes 0640 so the hermes service user can read it. (+11 more)

### Community 227 - "test_hermes_plugins.py"
Cohesion: 0.47
Nodes (6): _Context, _install_registry_helpers(), _load_plugin(), test_calendar_plugin_registers_and_delegates_to_existing_toolset(), test_invoke_plugin_allows_researcher_profile(), test_invoke_plugin_is_fail_closed_for_unallowed_profiles()

### Community 228 - "calendar_create_event.json"
Cohesion: 0.33
Nodes (5): additionalProperties, $id, $schema, title, type

### Community 229 - "allowedModelProvidersExact"
Cohesion: 0.33
Nodes (6): allOf, maxItems, minItems, type, uniqueItems, allowedModelProvidersExact

### Community 230 - "validate_artifacts.py"
Cohesion: 0.39
Nodes (16): add_error(), _is_skippable_parse_path(), load_json(), load_yaml(), main(), Any, Path, validate_cursor_direct_package() (+8 more)

### Community 233 - "install.sh"
Cohesion: 0.60
Nodes (4): install_profile_assets(), PYTHONPATH, install.sh script, verify_generated_model_providers()

### Community 239 - "enum"
Cohesion: 0.40
Nodes (6): items, modelProviderId, enum, cursor, opencodex, enum

### Community 240 - "enum"
Cohesion: 0.67
Nodes (3): enum, business_credentials, none

## Knowledge Gaps
- **1394 isolated node(s):** `構成`, `前提`, `Cursor Direct（必須）`, `Opencodex（非 Cursor 推論）と OpenAI 互換設定（任意）`, `OpenAI API 互換 endpoint を Opencodex で使用` (+1389 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **24 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `PendingRunLedger` connect `Validation Tests` to `Security Controls Cluster 1`, `Cursor Runtime`?**
  _High betweenness centrality (0.006) - this node is a cross-community bridge._
- **Why does `$defs` connect `Profile Policies Cluster 91` to `allowedModelProvidersExact`, `Profile Policies Cluster 137`, `enum`, `required`, `Profile Policies Cluster 121`?**
  _High betweenness centrality (0.005) - this node is a cross-community bridge._
- **Why does `properties` connect `Schema Contracts Cluster 83` to `shared-reference.schema.json`, `Schema Contracts Cluster 168`, `Schema Contracts Cluster 169`, `Schema Contracts Cluster 170`, `Schema Contracts Cluster 171`, `Schema Contracts Cluster 172`, `Schema Contracts Cluster 173`, `Schema Contracts Cluster 174`, `Profile Policies Cluster 175`, `Schema Contracts Cluster 176`, `Schema Contracts Cluster 177`, `Profile Policies Cluster 84`, `Schema Contracts Cluster 54`, `enum`, `Schema Contracts Cluster 153`, `Schema Contracts Cluster 123`, `Schema Contracts Cluster 93`?**
  _High betweenness centrality (0.004) - this node is a cross-community bridge._
- **Are the 4 inferred relationships involving `ReferenceRepository` (e.g. with `CalendarService` and `EventReference`) actually correct?**
  _`ReferenceRepository` has 4 INFERRED edges - model-reasoned connections that need verification._
- **Are the 8 inferred relationships involving `CalendarService` (e.g. with `CalendarProvider` and `ExternalCalendarEvent`) actually correct?**
  _`CalendarService` has 8 INFERRED edges - model-reasoned connections that need verification._
- **What connects `構成`, `前提`, `Cursor Direct（必須）` to the rest of the system?**
  _1394 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Security Controls` be split into smaller, more focused modules?**
  _Cohesion score 0.003898635477582846 - nodes in this community are weakly interconnected._