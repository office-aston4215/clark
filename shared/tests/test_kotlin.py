from clark.protocol import kotlin


def test_committed_kotlin_matches_the_models():
    """Fails when `clark.protocol` changed without `python -m clark.protocol.kotlin` being run and committed."""
    assert kotlin.TARGET.read_text(encoding="utf-8") == kotlin.render()


def test_committed_ui_contract_matches_the_models():
    """Fails when `clark.protocol.ui` changed without `python -m clark.protocol.kotlin` being run and committed."""
    assert kotlin.UI_TARGET.read_text(encoding="utf-8") == kotlin.render_ui()


def test_committed_ui_views_match_the_models():
    """Fails when `clark.protocol.ui_views` changed without `python -m clark.protocol.kotlin` being run and
    committed."""
    text = kotlin.render_views()
    assert kotlin.VIEWS_TARGET.read_text(encoding="utf-8") == text
    assert '@SerialName("used_by") val usedBy: List<String>,' in text and "val pinned: Int?," in text


def test_ui_contract_names_its_own_package_and_defaults():
    text = kotlin.render_ui()
    assert "package com.aston4215.clark.ui" in text
    assert "val protocol: String = UI_PROTOCOL," in text
    assert "data class Call(" in text and "val args: JsonObject," in text
    assert "data class Outcome(" in text and ") : ApiMessage" in text
