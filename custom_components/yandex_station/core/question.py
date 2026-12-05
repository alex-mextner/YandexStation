"""Decode question replies without treating transport acknowledgements as speech."""

ERROR_CODES = {
    "text_unavailable",
    "timeout",
    "transport_error",
    "station_error",
    "protocol_error",
}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _keys(value):
    return sorted(key[:64] for key in _mapping(value) if isinstance(key, str))[:24]


def _response(data):
    vins = _mapping(data.get("vinsResponse"))
    container = _mapping(vins.get("payload")) or vins
    return container.get("response")


def _diagnostics(data, response):
    """Describe known containers without storing credentials or unrelated values."""
    vins = _mapping(data.get("vinsResponse"))
    response = _mapping(response)
    voice = _mapping(response.get("voice_response"))
    return {
        "packet_keys": _keys(data),
        "vins_keys": _keys(vins),
        "payload_keys": _keys(vins.get("payload")),
        "response_keys": _keys(response),
        "card_keys": _keys(response.get("card")),
        "voice_response_keys": _keys(voice),
        "output_speech_keys": _keys(response.get("output_speech")),
        "voice_output_speech_keys": _keys(voice.get("output_speech")),
        "is_streaming": bool(response.get("is_streaming")),
        "has_voice_response": voice.get("has_voice_response") is True,
    }


def _directive_link(directive, title):
    directive = _mapping(directive)
    uri = _mapping(directive.get("payload")).get("uri")
    if directive.get("name") == "open_uri" and isinstance(uri, str):
        return f"\n[{title}]({uri})"
    return ""


def _button_links(button):
    button = _mapping(button)
    if button.get("type") != "action" or not isinstance(button.get("title"), str):
        return ""
    directives = button.get("directives")
    if not isinstance(directives, list):
        return ""
    return "".join(
        _directive_link(directive, button["title"]) for directive in directives
    )


def _card_text(card):
    card = _mapping(card)
    text = card.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    buttons = card.get("buttons")
    if card.get("type") == "text_with_button" and isinstance(buttons, list):
        text += "".join(_button_links(button) for button in buttons)
    return text


def _answer(response):
    cards = response.get("cards")
    cards = cards if isinstance(cards, list) else []
    voice = _mapping(response.get("voice_response"))
    candidates = [
        response.get("card"),
        *cards,
        response.get("output_speech"),
        voice.get("output_speech"),
    ]
    for candidate in candidates:
        text = _card_text(candidate)
        if text is not None:
            return text
    return None


def parse_question(data):
    """Keep actual answer text, streaming state and sanitized response structure."""
    response = _response(data)
    result = {"status": data.get("status"), "diagnostics": _diagnostics(data, response)}
    if data.get("status") != "SUCCESS":
        result["error"] = "station_error"
        return result
    if not data.get("vinsResponse"):
        return result
    if not isinstance(response, dict):
        result["error"] = "protocol_error"
        return result
    if response.get("is_streaming"):
        result["is_streaming"] = True
    text = _answer(response)
    if text is not None:
        result.update(type="simple_text", text=text)
    return result


def remember_question_result(previous, result):
    """Keep meaningful response structure when a later packet is only an ACK."""
    diagnostics = result["diagnostics"]
    if result.get("error") or diagnostics["vins_keys"] or not previous:
        return result
    return {
        **previous,
        "diagnostics": {
            **previous["diagnostics"],
            "ack_received": True,
            "last_packet_keys": diagnostics["packet_keys"],
        },
    }


def question_complete(result):
    """Require final text, or an explicit error, for a question waiter."""
    if result.get("error"):
        return True
    return (
        isinstance(result.get("text"), str)
        and bool(result["text"].strip())
        and not result.get("is_streaming")
    )


def question_failure(last_result, error):
    """Preserve observed structure while dropping incomplete or missing speech."""
    return {
        "error": error,
        "status": last_result.get("status"),
        "diagnostics": dict(_mapping(last_result.get("diagnostics"))),
    }


def response_event(card):
    """Return either real response text or an explicit separate failure event."""
    card = _mapping(card)
    text = _card_text(card)
    if (
        text is not None
        and not card.get("error")
        and card.get("status") in (None, "SUCCESS")
        and not card.get("is_streaming")
    ):
        return "response", {"text": text, "response_status": "text"}
    error = card.get("error")
    if not isinstance(error, str) or error not in ERROR_CODES:
        error = "transport_error" if error else "text_unavailable"
    return "response_error", {
        "error": error,
        "response_status": "error",
        "status": card.get("status"),
        "diagnostics": dict(_mapping(card.get("diagnostics"))),
    }
