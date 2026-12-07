"""Crema: session_search's profile argument tells the model other accounts' chats are not its to read."""
from tools.session_search_tool import SESSION_SEARCH_SCHEMA


def test_profile_argument_warns_that_other_profiles_are_other_peoples_accounts():
    text = SESSION_SEARCH_SCHEMA["parameters"]["properties"]["profile"]["description"]
    assert "Where one server hosts several accounts" in text
    assert "another person's account: do not pass it" in text
