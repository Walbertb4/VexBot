import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MEMORY_FILE = PROJECT_ROOT / "memory.json"
MAX_FACTS = 50


def load_facts(path: Path = MEMORY_FILE) -> list[str]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(item).strip() for item in data if str(item).strip()]
    except (OSError, ValueError):
        pass
    return []


def _save_facts(facts: list[str], path: Path = MEMORY_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(facts[:MAX_FACTS], ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def add_fact(fact: str, path: Path = MEMORY_FILE) -> str:
    cleaned = fact.strip()
    if not cleaned:
        return "Empty fact ignored."
    facts = load_facts(path)
    if any(f.casefold() == cleaned.casefold() for f in facts):
        return f"Already remembered: {cleaned}"
    facts.append(cleaned)
    _save_facts(facts, path)
    return f"Remembered: {cleaned}"


def remove_fact(keyword: str, path: Path = MEMORY_FILE) -> str:
    cleaned = keyword.strip().casefold()
    if not cleaned:
        return "Provide a keyword to forget."
    facts = load_facts(path)
    kept = [f for f in facts if cleaned not in f.casefold()]
    removed = len(facts) - len(kept)
    if removed == 0:
        return f"No saved memory matched '{keyword}'."
    _save_facts(kept, path)
    return f"Forgot {removed} saved item(s) matching '{keyword}'."


def clear_facts(path: Path = MEMORY_FILE) -> int:
    facts = load_facts(path)
    count = len(facts)
    if count:
        _save_facts([], path)
    return count


def replace_facts(lines: list[str], path: Path = MEMORY_FILE) -> list[str]:
    """Replace all saved facts with non-empty, case-insensitive deduplicated lines."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in lines:
        item = str(raw).strip()
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(item)
        if len(cleaned) >= MAX_FACTS:
            break
    _save_facts(cleaned, path)
    return cleaned


def format_memory_prompt(path: Path = MEMORY_FILE) -> str:
    facts = load_facts(path)
    if not facts:
        return ""
    lines = "\n".join(f"- {f}" for f in facts)
    return f"\nSaved user preferences & facts (always follow these):\n{lines}"
