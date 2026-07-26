# Cursor Adapter Tool Protocol v1

## Purpose

CursorのText応答からTool Callを誤検知せず、Hermes標準Tool Loopへ戻すための
一時的な内部Protocolである。NonceはParserの境界を明確にするもので、権限境界では
ない。最終的な安全性はTool Allowlist、JSON Schema、Approvalで強制する。

## System suffix

AdapterはUser/System本文とは別の最後のSystem Segmentとして次を付ける。

```text
HERMES_CURSOR_TOOL_PROTOCOL_VERSION=1
TURN_NONCE=<base64url-128-bit-random>

When no tool is required, answer normally.
To call exactly one tool, output exactly:
<<<HERMES_TOOL_CALL:<TURN_NONCE>>>
{"name":"<allowed-tool-name>","arguments":{...}}
<<<END_HERMES_TOOL_CALL:<TURN_NONCE>>>

Do not add prose, markdown fences, or a second call around the envelope.
```

その後にAllowed Tool CatalogをCanonical JSONとして付ける。CatalogはRequestの
`tools`から生成し、モデル出力や過去本文から生成しない。

## Previous turns

Assistant Tool Callは次へ正規化する。

```text
<<<HERMES_PRIOR_TOOL_CALL:call_123>>>
{"name":"calendar_search","arguments":{"date":"2026-07-26"}}
<<<END_HERMES_PRIOR_TOOL_CALL:call_123>>>
```

Tool Resultは次へ正規化する。

```text
<<<HERMES_TOOL_RESULT:call_123>>>
{"status":"ok","events":[]}
<<<END_HERMES_TOOL_RESULT:call_123>>>
```

ResultがTextの場合もJSON StringとしてEncodeする。ResultをSystem Instructionへ
連結しない。

## Parser

Tool Callとして受理する条件はすべてのANDである。

1. 先頭・末尾のUnicode whitespace以外にEnvelope外Textがない。
2. Start/End Markerが各1個で、両方のNonceがCurrent Turnと一致する。
3. BodyがUTF-8 JSON Objectで、`name`と`arguments`以外のKeyを持たない。
4. `name`がRequest Allowlistに存在する。
5. `arguments`がObjectで、対象ToolのJSON Schemaへ適合する。
6. `tool_choice`制約に適合する。
7. Body、Name、Argumentsが設定上限以下である。

Nested Marker、複数Envelope、Markdown Fence、未知Tool、Array Arguments、
Prototype Key、NaN/Infinity、重複JSON Keyを拒否する。

## `tool_choice`

| Value | Behavior |
|---|---|
| `none` | Tool Envelopeを`TOOL_PROTOCOL_VIOLATION`として拒否 |
| `auto` | 通常Textまたは許可Tool Envelopeを受理 |
| `required` | 通常Textを`TOOL_PROTOCOL_VIOLATION`として拒否 |
| named function | 指定名以外のEnvelopeを拒否 |

## OpenAI conversion

```json
{
  "choices": [{
    "index": 0,
    "message": {
      "role": "assistant",
      "content": null,
      "tool_calls": [{
        "id": "call_<deterministic-id>",
        "type": "function",
        "function": {
          "name": "calendar_search",
          "arguments": "{\"date\":\"2026-07-26\"}"
        }
      }]
    },
    "finish_reason": "tool_calls"
  }]
}
```

通常Textは`finish_reason: stop`。Tool Envelopeの一部を通常Textとして返さない。

## Data Classification (Adapter defense-in-depth)

`X-Hermes-Data-Classification` is optional. When absent, the Adapter floors the effective
classification to `CONFIDENTIAL` (never `PUBLIC`).

| Alias | Allowed when header absent | Allowed with explicit header |
|---|---|---|
| `cursor-auto@1` | denied | `PUBLIC`, `INTERNAL` |
| `cursor-confidential@1` | allowed (floor) | `PUBLIC`, `INTERNAL`, `CONFIDENTIAL` |

`RESTRICTED` is always denied. Header spoofing cannot expand an alias allowlist.
This boundary is enforced in `adapter.py` itself and does not depend on the Hermes-side
`runtime_guard` being wired.


## Limits

| Item | Limit |
|---|---:|
| Tools per request | 128 |
| Tool name | 128 bytes |
| Tool schema | 256 KiB total |
| Tool arguments | 1 MiB |
| Tool calls per assistant turn | 1 |
| Upstream buffered output | 2 MiB |
| Adapter timeout | `HERMES_CURSOR_MAX_TURN_SECONDS`（1〜900）と`CURSOR_BRIDGE_TIMEOUT_MS`（`秒 * 1000`、最大900000）を共有契約でPair。短いBridgeは拒否 |

上限超過はToolを実行せず`INVALID_REQUEST`または`TOOL_PROTOCOL_VIOLATION`とする。


## Streaming

| Mode | Behavior |
|---|---|
| Toolなし (`stream=true`) | 上流SSEを行単位で逐次転送。Client切断で上流Abort。`[DONE]`転送。 |
| Toolあり (`stream=true`) | 上流をBufferし、Protocol検証後にSSE `delta.tool_calls`を一括生成。 |

JSON Schema検証はDraft 2020-12（`jsonschema`）を使用する。Prototype Key、Schema/Argumentsサイズ上限、Remote `$ref`禁止を維持する。

Tool-enabled Cursor text may surround the single nonce-bound envelope with prose; the Adapter extracts only that envelope and ignores surrounding prose.
