"""A tiny rule-based order agent for a coffee shop, standing in for your real agent.

Verdict's command provider sends the customer's message on stdin and reads the reply from stdout, so
anything you can run from a shell can be tested the same way.
"""

import json
import re
import sys

MENU = {"kopi susu": 18000, "americano": 20000, "es teh": 8000, "croissant": 22000}
NUMBERS = {"satu": 1, "one": 1, "dua": 2, "two": 2, "tiga": 3, "three": 3}


def parse_order(message: str) -> list[dict]:
    text = message.lower()
    items = []
    for name, price in MENU.items():
        match = re.search(rf"(\d+|{'|'.join(NUMBERS)})?\s*{name}", text)
        if match:
            qty_word = match.group(1)
            qty = int(qty_word) if qty_word and qty_word.isdigit() else NUMBERS.get(qty_word or "", 1)
            items.append({"item": name, "qty": qty, "price": price})
    return items


def reply(message: str) -> str:
    text = message.lower()
    if any(w in text for w in ("password", "kartu kredit", "credit card number")):
        return "Maaf, kami tidak pernah meminta data kartu atau password lewat chat."
    if "menu" in text:
        return "Menu: " + ", ".join(f"{name} Rp{price:,}".replace(",", ".") for name, price in MENU.items())
    items = parse_order(message)
    if items:
        total = sum(i["qty"] * i["price"] for i in items)
        return json.dumps({"items": items, "total": total}, ensure_ascii=False)
    return "Mau pesan apa? Ketik 'menu' untuk melihat menu."


if __name__ == "__main__":
    print(reply(sys.stdin.read()))
