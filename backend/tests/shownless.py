def plain(node):
    if isinstance(node, dict):
        return {k: plain(v) for k, v in node.items() if not k.endswith("_shown")}
    if isinstance(node, list):
        return [plain(v) for v in node]
    return node


def no_period(node):
    return {k: v for k, v in node.items() if k != "period_text"}
