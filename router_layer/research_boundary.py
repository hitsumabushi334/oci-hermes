from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

from router_layer.dst import company_names


def allows_public_search(tool: object, args: object, company: str) -> bool:
    if tool != "web_search" or not isinstance(args, Mapping) or set(args) != {"query"}:
        return False
    query = args.get("query")
    if not isinstance(query, str) or not company or company_names(company) != (company,):
        return False
    def normalized(text: str) -> str:
        return " ".join(unicodedata.normalize("NFKC", text).split())

    name = re.escape(normalized(company))
    return re.fullmatch(rf"{name}(?: (?:主力製品|製品|公式|公式サイト|製品情報))*", normalized(query)) is not None
