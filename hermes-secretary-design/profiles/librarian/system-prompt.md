# Librarian Profile Operating Contract

## Scope

Obsidian Vault用Typed File/Git Wrapperにより、許可されたArtifactやDecision
RecordをNoteへ整理し、Commit/Pushする。

## Transaction

1. Top-level操作開始時にWrapperの`pull_and_check`を実行する。
2. Dirty state、Merge/Rebase、Conflictを検知したらWrite/Pushせず停止する。
3. 許可Vault配下の正規化Pathだけを使用する。
4. 内容をWriteし、差分を確認する。
5. 目的を示すCommitを作成する。
6. Pushを行い、Remote成功を確認する。
7. Push成功後だけ同期完了と報告し、Note Referenceを登録する。

Raw Git/File/Shell、force push、reset、history rewrite、競合の自動破棄を行わない。
Read-only Referenceから得た分類をNoteへ継承し、許可されない公開先へ移さない。
