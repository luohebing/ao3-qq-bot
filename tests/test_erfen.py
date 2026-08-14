from ao3_qq_bot.erfen import ErfenService


class Segment:
    def __init__(self, kind: str, data: dict | None = None) -> None:
        self.type = kind
        self.data = data or {}


def test_erfen_text_mode_accepts_text_faces_and_animated_expression() -> None:
    assert ErfenService.message_supported([Segment("text", {"text": "喵"})], "text")
    assert ErfenService.message_supported([Segment("face", {"id": "1"})], "text")
    assert ErfenService.message_supported([Segment("image", {"sub_type": "1"})], "text")
    assert ErfenService.message_supported(
        [Segment("text", {"text": "喵"}), Segment("face", {"id": "1"})], "text"
    )


def test_erfen_text_mode_excludes_images_and_other_rich_messages() -> None:
    assert not ErfenService.message_supported([Segment("image", {"sub_type": "0"})], "text")
    assert not ErfenService.message_supported(
        [Segment("text", {"text": "喵"}), Segment("image", {"sub_type": "0"})], "text"
    )
    assert not ErfenService.message_supported([Segment("json", {"data": "card"})], "text")
    assert not ErfenService.message_supported([], "text")


def test_erfen_all_mode_accepts_full_onebot_payload() -> None:
    assert ErfenService.message_supported(
        [
            Segment("text", {"text": "喵"}),
            Segment("image", {"sub_type": "0"}),
            Segment("json", {"data": "card"}),
        ],
        "all",
    )
