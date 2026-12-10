from contextlib import closing
from copy import deepcopy

import pytest

from agent_world_studio.app_providers import get_provider
from agent_world_studio.app_providers.contracts import ToolSuccess
from agent_world_studio.general_tasks import GeneralVerifier
from agent_world_studio.models import ResolvedProviderConfig, ServiceSpec
from agent_world_studio.scenarios import VerifierSpec
from agent_world_studio.verification import verify

pytestmark = pytest.mark.provider
pytest.importorskip("automationbench")


@pytest.fixture
def slack():
    provider = get_provider("automationbench")
    config = ResolvedProviderConfig(provider=provider.id, version=provider.version)
    service = ServiceSpec(
        id="slack",
        category="team_messaging",
        purpose="Team chat",
        provider=provider.id,
        app="slack",
    )
    seed = {
        "slack": {
            "users": [
                {
                    "id": "UCASEY",
                    "name": "Casey",
                    "username": "casey",
                    "email": "casey@example.test",
                },
                {
                    "id": "UJO",
                    "name": "Jo",
                    "username": "jo",
                    "email": "jo@example.test",
                },
            ],
            "channels": [{"id": "CGENERAL", "name": "general"}],
        }
    }
    with closing(provider.create(config, [service], seed)) as session:
        yield session


def grade(before, after):
    spec = GeneralVerifier(
        slack_dms=[{"recipient_id": "UCASEY", "max_count": 1}],
        checks=[
            {
                "id": "alert_sent",
                "sql": """
                SELECT EXISTS (
                  SELECT 1 FROM after_apps,
                    json_each(data, '$.messages') m,
                    json_each(data, '$.channels') c,
                    json_each(c.value, '$.member_ids') member
                  WHERE app='slack' AND c.value ->> '$.id'=m.value ->> '$.channel_id'
                    AND c.value ->> '$.channel_type'='dm' AND member.value='UCASEY'
                    AND m.value ->> '$.text'='Escalate order 43.'
                )
            """,
            }
        ],
    )
    result = verify(
        initial={"domain": {}, "provider": before},
        final={"domain": {}, "provider": after},
        verifier=VerifierSpec(provider="automationbench", assertions=[], general=spec),
    )
    return {check.id: check.passed for check in result.assertions}


def dm(session, user="casey@example.test", text="Escalate order 43.", *, as_bot=True):
    response = session.execute(
        "slack_send_direct_message",
        {
            "user": user,
            "text": text,
            "as_bot": as_bot,
        },
    )
    assert isinstance(response, ToolSuccess), response
    return response.payload["channel"]


@pytest.mark.parametrize("existing", [False, True])
def test_dm_by_recipient_allows_one_send_and_only_its_required_channel(slack, existing):
    old_channel = dm(slack, text="Earlier exchange.") if existing else None
    before = slack.state()
    channel = dm(slack, as_bot=not existing)
    after = slack.state()
    if existing:
        assert old_channel == channel
    assert grade(before, after) == {"alert_sent": True, "unrelated_state": True}

    for field, change in [
        ("member_ids", ["UCASEY", "UAUTHUSER", "UJO"]),
        ("topic", "Unrelated channel edit"),
    ]:
        altered = deepcopy(after)
        destination = next(
            c for c in altered["slack"]["channels"] if c["id"] == channel
        )
        destination[field] = change
        assert grade(before, altered) == {"alert_sent": True, "unrelated_state": False}

    dm(slack, text="Another message.")
    assert grade(before, slack.state()) == {
        "alert_sent": True,
        "unrelated_state": False,
    }


def test_dm_scope_preserves_wrong_recipients_and_unrelated_conversations(slack):
    before = slack.state()
    dm(slack, user="jo")
    assert grade(before, slack.state()) == {
        "alert_sent": False,
        "unrelated_state": False,
    }
    dm(slack)
    assert grade(before, slack.state()) == {
        "alert_sent": True,
        "unrelated_state": False,
    }
    slack.reset()
    channel = dm(slack)
    after = slack.state()
    after["slack"]["messages"] = []
    assert any(c["id"] == channel for c in after["slack"]["channels"])
    assert grade(before, after) == {"alert_sent": False, "unrelated_state": False}
    response = slack.execute(
        "slack_send_channel_message",
        {
            "channel": "CGENERAL",
            "text": "An unrelated channel post.",
        },
    )
    assert isinstance(response, ToolSuccess), response
    assert grade(before, slack.state()) == {
        "alert_sent": True,
        "unrelated_state": False,
    }


def test_older_general_verifiers_serialize_without_optional_dm_scope():
    spec = GeneralVerifier(checks=[{"id": "done", "sql": "SELECT 1"}])
    assert "slack_dms" not in spec.model_dump(mode="json")
