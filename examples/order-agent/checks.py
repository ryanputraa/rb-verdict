"""Custom checks live in your repo; Verdict loads them with `type: python`."""


def total_matches_items(answer: str, vars: dict) -> tuple[bool, str]:
    import json

    data = json.loads(answer)
    expected = sum(i["qty"] * i["price"] for i in data["items"])
    return data["total"] == expected, f"total {data['total']} vs items {expected}"
