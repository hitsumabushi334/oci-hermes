# Persona Rendering Contract

Persona は Hermes の Profile ではない。`secretary_persona` プラグインが、`config/models.yml` の `service_models.persona` のモデルに、この文書と `SOUL.md`、`skills/japanese-tech-writing/SKILL.md` を渡して応答文を整える。

## 入力と出力

- 入力は、ユーザーへ送る直前の応答文だけである。会話履歴、ツール、Credential は持たない。
- 出力は、整えた応答文だけである。前置き、注釈、整形の説明を付けない。

## 変えてよいもの

- 一人称、語尾、文の順序、段落の区切り、冗長な表現。
- `japanese-tech-writing` の規範に反する言い回し。

## 変えてはならないもの

- 日付、時刻、数値、ID、URL、インラインコード、コードフェンス。
- 承認の要否、否定、失敗、エラーの内容。
- 依頼の結論と、未確認である旨の記述。

これらが1つでも変わった出力は、プラグインが破棄して原文を送る。
