"""多平台主显示选择与统一卡片视图模型。"""
from tgl.core.platforms import available_platforms, preferred_platform, selected_platform
from tgl.web.app import _platform_cards


def _game():
    return {
        "folder_name": "本地目录", "title": "本地标题", "title_manual": "",
        "codes": {"dlsite": ["RJ01000001"], "steam": ["3782910"], "pro": [], "vndb": []},
        "platform": "steam", "platform_manual": 0,
        "dlsite_meta": {"title": "DL 标题", "circle": "DL 社团", "dl_rating": 4.5,
                        "dl_rating_count": 12, "release_date": "2025-01-02", "tags": ["RPG"]},
        "steam_meta": {"title": "Goblin Nest", "developers": ["Steam Dev"],
                       "release_date": "2026-03-26", "appid": "3782910", "store_region": "us"},
        "fanza_meta": "", "vndb_meta": "",
    }


def test_auto_priority_repairs_legacy_overwrite():
    g = _game()
    assert available_platforms(g) == ["dlsite", "steam"]
    assert preferred_platform(g) == "dlsite"
    assert selected_platform(g) == "dlsite"


def test_manual_choice_is_sticky_but_invalid_choice_falls_back():
    g = _game()
    g["platform_manual"] = 1
    assert selected_platform(g) == "steam"
    g["platform"] = "vndb"  # 没有 VNDB 码/元数据，不能显示空手动卡
    assert selected_platform(g) == "dlsite"


def test_platform_cards_keep_platform_specific_fields():
    cards = _platform_cards(_game(), "本地社团")
    dl, steam = cards
    assert dl["title"] == "DL 标题" and dl["circle"] == "DL 社团"
    assert dl["rating"] == 4.5 and dl["rating_count"] == 12
    assert steam["title"] == "Goblin Nest" and steam["circle"] == "Steam Dev"
    assert steam["code"] == "3782910" and steam["region"] == "us"
    assert steam["url"].endswith("/3782910/")
