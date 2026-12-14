"""``GET /chat-ui/conversations/stream-active``: chats with a turn running.

The chat-ui sidebar polls it to animate the rows of chats that are processing.
These tests cover the empty case, a running turn of the caller, a finished run
and a run on a chat of another user (never revealed).
"""

from src.api.v1 import chat as chat_mod
from src.test.test_api_contract_responses import CONV, client  # noqa: F401 (fixture)

URL = "/chat-ui/conversations/stream-active"


def _run(cid: str, *, done: bool = False) -> chat_mod.BackgroundChatRun:
    run = chat_mod.BackgroundChatRun(cid)
    run.is_done = done
    return run


def test_stream_active_lists_only_running_chats_of_the_caller(client, monkeypatch):  # noqa: F811
    """No run -> empty list; a running turn on the caller's chat is listed,
    while finished runs and chats the caller does not own are left out."""
    monkeypatch.setattr(chat_mod, "_background_runs", {})
    res = client.get(URL)
    assert res.status_code == 200, res.text
    assert res.json() == {"conversation_ids": []}

    monkeypatch.setattr(
        chat_mod,
        "_background_runs",
        {
            CONV: _run(CONV),
            "conv-of-someone-else": _run("conv-of-someone-else"),
        },
    )
    res = client.get(URL)
    assert res.status_code == 200, res.text
    assert res.json() == {"conversation_ids": [CONV]}

    monkeypatch.setattr(chat_mod, "_background_runs", {CONV: _run(CONV, done=True)})
    res = client.get(URL)
    assert res.json() == {"conversation_ids": []}
