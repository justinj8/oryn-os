"""A customer waiting for a person, over the API: what the person sees, and what the customer gets."""

import asyncio
import uuid

import pytest
from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import AuditLog, SbMessage
from tests.factories import auth_headers, make_api_key, make_member, make_membership, make_tenant, make_user
from tests.orchestration.test_operator_loop import Roles, with_llm
from tests.orchestration.wf_helpers import worker


def _support(ctx, messages) -> tuple[str, dict]:
    last = messages[-1]
    if last.role == "user" and "hours" in last.content:
        return "docs.search", {"query": "opening hours"}
    if last.role == "user" and "person" in last.content:
        return "control.escalate_to_human", {"reason": "They asked for a person"}
    return "control.finish", {"summary": "done", "reply": "We open at nine."}


@pytest.fixture
def people(acts):
    return with_llm(acts, Roles({"support": _support, "scheduler": _support}))


@pytest.fixture
async def priya(tenant) -> dict[str, str]:
    user = await make_user("priya@acme.test", name="Priya Shah")
    await make_membership(tenant, user, Role.operator)
    return auth_headers(user, tenant)


async def _chat(api, text: str, session: str = "s1") -> dict:
    r = await api.post(f"/api/chat/acme/sessions/{session}/messages", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


async def _waiting(api, headers) -> dict:
    (one,) = (await api.get("/api/approvals?status=pending", headers=headers)).json()
    assert one["kind"] == "customer"
    return one


async def test_a_person_sees_the_chat_answers_it_and_hands_it_back(api, temporal_env, tenant, people, priya) -> None:
    async with worker(temporal_env.client, people):
        await _chat(api, "what are your hours?")
        await _chat(api, "I want a person")
        await _chat(api, "are you there?")
        waiting = await _waiting(api, priya)
        assert waiting["risk_reasons"] == ["They asked for a person"] and waiting["options"] == ["hand_back", "done"]
        assert waiting["can_decide"] and waiting["customer_message"] == "are you there?"
        # It waits for as long as it takes: it is never turned down, and never goes out of anyone's hands.
        assert waiting["expires_at"] is None and waiting["escalates_to"] is None
        url = f"/api/approvals/{waiting['id']}"
        chat = (await api.get(f"{url}/conversation", headers=priya)).json()
        assert chat["channel"] == "chat" and chat["can_reply"] and chat["owes_reply"] and not chat["more"]
        assert [m["said_by"] for m in chat["messages"]] == ["customer", "agent"] * 3
        assert [(d["what"], d["ok"]) for d in chat["agent_did"]] == [
            ("Searched your documents for “opening hours”", True)
        ]

        page = (await api.get(f"{url}/conversation?limit=2", headers=priya)).json()
        assert [m["id"] for m in page["messages"]] == [m["id"] for m in chat["messages"][-2:]] and page["more"]
        earlier = f"{url}/conversation?limit=10&before={page['messages'][0]['id']}"
        rest = (await api.get(earlier, headers=priya)).json()
        assert [m["id"] for m in rest["messages"]] == [m["id"] for m in chat["messages"][:-2]] and not rest["more"]

        body = {"text": " Hi, Priya here. ", "message_id": "m1"}
        sent = await asyncio.gather(*(api.post(f"{url}/reply", headers=priya, json=body) for _ in range(2)))
        assert [r.status_code for r in sent] == [204, 204]
        chat = (await api.get(f"{url}/conversation", headers=priya)).json()
        last = chat["messages"][-1]
        assert (last["said_by"], last["name"], last["text"]) == ("person", "Priya Shah", "Hi, Priya here.")
        assert sum(m["said_by"] == "person" for m in chat["messages"]) == 1 and not chat["owes_reply"]

        # The customer closed the page meanwhile. It is there when they open it again, without the person's name.
        lines = (await api.get("/api/chat/acme/sessions/s1/messages")).json()
        assert lines[-1]["body"] == "Hi, Priya here." and lines[-1]["from_person"] and not lines[-2]["from_person"]
        assert "Shah" not in str(lines)

        wrong = await api.post(f"{url}/decision", headers=priya, json={"approved": False})
        assert wrong.status_code == 422 and "Hand the chat back" in wrong.json()["detail"]
        r = await api.post(
            f"{url}/decision", headers=priya, json={"approved": True, "choice": "hand_back", "comment": "VIP"}
        )
        assert r.status_code == 200 and r.json()["response"] == {"choice": "hand_back"}
        chat = (await api.get(f"{url}/conversation", headers=priya)).json()
        assert not chat["can_reply"] and not chat["owes_reply"]
        late = await api.post(f"{url}/reply", headers=priya, json={"text": "wait", "message_id": "m2"})
        assert late.status_code == 409 and late.json()["detail"].startswith("Priya Shah has just handed this chat back")
    async with owner_session() as s:
        audited = (await s.execute(select(AuditLog.action).order_by(AuditLog.created_at))).scalars().all()
    assert "customer.replied" in audited and "customer.handed_back" in audited


async def test_who_may_answer(api, temporal_env, tenant, people, priya) -> None:
    viewer = auth_headers(await make_member(tenant, Role.viewer), tenant)
    other = await make_tenant("other")
    stranger = auth_headers(await make_member(other, Role.owner), other)
    _, key = await make_api_key(tenant)
    async with worker(temporal_env.client, people):
        await _chat(api, "I want a person")
        url = f"/api/approvals/{(await _waiting(api, priya))['id']}"
        reply = {"text": "Hi", "message_id": "m1"}
        for headers, read, write in ((viewer, 200, 403), (stranger, 404, 404), (key, 200, 403)):
            assert (await api.get(f"{url}/conversation", headers=headers)).status_code == read
            assert (await api.post(f"{url}/reply", headers=headers, json=reply)).status_code == write
        blank = await api.post(f"{url}/reply", headers=priya, json={"text": "  ", "message_id": "m1"})
        assert blank.status_code == 422
        nothing = f"/api/approvals/{uuid.uuid4()}/conversation"
        assert (await api.get(nothing, headers=priya)).status_code == 404


async def test_texting_while_a_person_has_the_chat(api, temporal_env, tenant, people, priya) -> None:
    async def text(body: str, sid: str) -> str:
        form = {"From": "+15550199", "Body": body, "MessageSid": sid}
        return (await api.post("/api/webhooks/acme/twilio/sms", data=form)).text

    async with worker(temporal_env.client, people):
        assert "connect you" in await text("a person please", "SM1")
        assert "A person from our team will reply here" in await text("hello?", "SM2")
        assert "<Message>" not in await text("anyone?", "SM3")
        url = f"/api/approvals/{(await _waiting(api, priya))['id']}"
        assert (await api.get(f"{url}/conversation", headers=priya)).json()["address"] == "+15550199"
        sent = await api.post(f"{url}/reply", headers=priya, json={"text": "Hi!", "message_id": "m1"})
        assert sent.status_code == 204
        chat = (await api.get(f"{url}/conversation", headers=priya)).json()
        assert chat["messages"][-1]["name"] == "Priya Shah"


async def test_a_caller_is_told_someone_will_call_back(api, temporal_env, tenant, people, priya) -> None:
    async with worker(temporal_env.client, people):
        form = {"From": "+15550199", "CallSid": "CA1", "SpeechResult": "a person please"}
        said = (await api.post("/api/webhooks/acme/twilio/voice", data=form)).text
        assert "call you back" in said and "<Hangup" in said
        waiting = await _waiting(api, priya)
        assert waiting["description"] == "Call +15550199 back" and waiting["options"] == ["done"]
        url = f"/api/approvals/{waiting['id']}"
        chat = (await api.get(f"{url}/conversation", headers=priya)).json()
        assert not chat["can_reply"] and chat["owes_reply"] and chat["address"] == "+15550199"
        assert chat["messages"][0]["text"] == "a person please"
        no = await api.post(f"{url}/reply", headers=priya, json={"text": "Hi", "message_id": "m1"})
        assert no.status_code == 422 and "Call them on +15550199" in no.json()["detail"]


async def test_email_while_a_person_has_the_chat_is_acknowledged_once(api, temporal_env, tenant, people, priya) -> None:
    async def email(text: str, mid: str) -> dict:
        body = {"from": "ann@example.com", "to": "hi@acme.test", "text": text, "message_id": mid}
        return (await api.post("/api/webhooks/acme/email/inbound", headers=priya, json=body)).json()

    async with worker(temporal_env.client, people):
        await email("a person please", "1")
        assert (await email("hello?", "2"))["text"].startswith("Thanks")
        assert await email("anyone?", "3") == {"text": "", "status": "with_person", "approval_id": None}
    async with owner_session() as s:
        out = (await s.execute(select(SbMessage).where(SbMessage.direction == "out"))).scalars().all()
    assert len(out) == 2 and {m.to_addr for m in out} == {"ann@example.com"}
