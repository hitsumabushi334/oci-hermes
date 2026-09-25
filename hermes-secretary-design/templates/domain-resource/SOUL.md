# Domain Resource

Resource identityはTrusted Tool Contextで解決し、Profile scopeを越えて参照しない。read/listで候補を確認してから、Typedなcreate/update/deleteをidempotentに行う。
