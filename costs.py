"""What the calls would have cost with API keys. You use subscriptions, so it is never a real bill.

Claude's CLI reports this itself. For Codex and Cursor it is their token counts times list prices.
"""
import json
import re
import threading
import time
import urllib.request
from dataclasses import dataclass

PRICES_URL = "https://models.dev/api.json"  # a public list. Nothing about you or the debate is sent.
MAKERS = ["anthropic", "openai", "xai", "google", "meta", "moonshotai", "zai", "deepseek"]
ONE_DAY = 24 * 60 * 60

NOTE = ("What these calls would have cost at API list prices. Your subscriptions cover them, so this is "
        "not a bill. Calls that were stopped or crashed are not counted. For Codex and Cursor, web "
        "search fees and surcharges for very long prompts are not counted either.")

_prices = {}  # model -> dollars per million tokens
_loaded_at = None
_lock = threading.Lock()  # argument threads finish at the same time, but one download is enough


@dataclass
class Usage:
    """The tokens of one call, and what they would have cost."""
    step: str
    speaker: str
    model: str
    new_input: int
    cached_input: int  # text the provider had seen before, which is much cheaper
    output: int  # includes thinking
    cost: float | None  # in dollars; None if the price is unknown

    @property
    def tokens(self):
        return self.new_input + self.cached_input + self.output

    @property
    def text(self):
        return f"{self.tokens:,} tokens · API cost {format_cost(self.cost)}"


def download_prices():
    request = urllib.request.Request(PRICES_URL, headers={"User-Agent": "debate-club"})
    with urllib.request.urlopen(request, timeout=15) as response:
        makers = json.load(response)
    return {name: model["cost"] for maker in MAKERS if maker in makers
            for name, model in makers[maker]["models"].items() if "cost" in model}


def price_of(model):
    """Dollars per million tokens, or None if unknown. Prices are downloaded once a day."""
    global _prices, _loaded_at
    with _lock:
        if _loaded_at is None or time.time() - _loaded_at > ONE_DAY:
            try:
                _prices, _loaded_at = download_prices(), time.time()
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass  # a missing price must never break a debate. Try again after the next call.
        return _prices.get(model)


def cost_of(model, new_input, cache_write, cached_input, output):
    """The price of some tokens in dollars, or None if unknown."""
    price = price_of(model)
    if not price or "input" not in price or "output" not in price:
        return None
    return (new_input * price["input"] + cache_write * price.get("cache_write", price["input"])
            + cached_input * price.get("cache_read", price["input"])
            + output * price["output"]) / 1_000_000


def format_cost(cost):
    if cost is None:
        return "unknown"
    return "under $0.01" if 0 < cost < 0.01 else f"${cost:,.2f}"


def total_cost(usages):
    known = [u.cost for u in usages if u.cost is not None]
    if not known:
        return "unknown"
    return ("" if len(known) == len(usages) else "at least ") + format_cost(sum(known))


def table(headings, rows):
    """A Markdown table. Line breaks and | inside a cell would break it."""
    lines = [headings, ["---"] * len(headings), *rows]
    return "\n".join("| " + " | ".join(re.sub(r"\s*\n\s*", " ", str(cell)).replace("|", "\\|")
                                      for cell in line) + " |" for line in lines)


def cost_title(usages):
    return f"Estimated API cost: {total_cost(usages)} · {sum(u.tokens for u in usages):,} tokens"


def cost_table(usages):
    """One row for each step and AI, then a total for each AI, then the total of everything."""
    def row(step, speaker, model, group):
        return [step, speaker, model, *(f"{sum(getattr(u, name) for u in group):,}" for name in
                                        ("new_input", "cached_input", "output")), total_cost(group)]

    steps, speakers = {}, {}
    for usage in usages:
        steps.setdefault((usage.step, usage.speaker, usage.model), []).append(usage)
        speakers.setdefault(usage.speaker, []).append(usage)
    rows = [row(*key, group) for key, group in steps.items()]
    rows += [row("**All steps**", f"**{speaker}**", "", group) for speaker, group in speakers.items()]
    rows.append(row("**Total**", "", "", usages))
    return table(["Step", "AI", "Model", "New input", "Cached input", "Output", "API cost"], rows)


def cost_markdown(usages):
    """The cost table for a saved file, collapsed."""
    return (f"<details>\n<summary>{cost_title(usages)}</summary>\n\n{cost_table(usages)}\n\n{NOTE}\n\n"
            "</details>")
