"""
类型字典
========
市场代码、指数风格等枚举值的中文翻译。
"""

# 市场代码 → 中文名称
MARKET_DICT = {
    "MSCI": "MSCI指数",
    "CSI":  "中证指数",
    "SSE":  "上交所指数",
    "SZSE": "深交所指数",
    "CICC": "中金指数",
    "SW":   "申万指数",
    "OTH":  "其他指数",
}


def get_market_name(code: str) -> str:
    """根据市场代码返回中文名称，未知代码返回原值"""
    return MARKET_DICT.get(code, code)
