import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_store():
    path = ROOT / "custom_components" / "ai_workspace" / "store.py"
    spec = importlib.util.spec_from_file_location("ai_workspace_store_hist", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.Store


Store = _load_store()


def _seed_messages(store, session_id: str, count: int) -> list[int]:
    ids = []
    for n in range(count):
        row = store.add_message(session_id, "user" if n % 2 == 0 else "assistant", f"m{n}")
        ids.append(row.id)
    return ids


def test_list_messages_page_newest_and_older(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    session = store.create_session("u1", "cursor")
    all_ids = _seed_messages(store, session.id, 120)
    full, more_tail = store.list_messages_page(session.id, limit=80)
    assert len(full) == 80
    assert full[0].id == all_ids[40]
    assert full[-1].id == all_ids[-1]
    assert more_tail is True

    older, more_old = store.list_messages_page(session.id, limit=40, before=full[0].id)
    assert len(older) == 40
    assert older[0].id == all_ids[0]
    assert older[-1].id == all_ids[39]
    assert more_old is False

    store.close()


def test_list_messages_without_limit_unchanged(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    session = store.create_session("u1", "cursor")
    _seed_messages(store, session.id, 5)
    assert len(store.list_messages(session.id)) == 5
    page, has_more = store.list_messages_page(session.id, limit=2)
    assert len(page) == 2
    assert has_more is True
    store.close()