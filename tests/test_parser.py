"""目录名解析测试（G 盘实测样本）。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core.parser import extract_circle, parse_name  # noqa: E402


def test_full_form():
    r = parse_name("[2023-10-14][RPG][官繁][RJ299002RJ305971RJ381409][Hoi Hoi Hoi]天堂地狱人妻与床催情偷窥")
    assert r.date == "2023-10-14"
    assert "RPG" in r.genre_tags
    assert r.circle == "Hoi Hoi Hoi"
    assert "天堂地狱人妻与床催情偷窥" in r.title


def test_date_prefix_and_size():
    r = parse_name("[2023-3-30][RPG][RJ439552][シロクロソフト]アルケミストクエスト_Ver01[1.25GB]")
    assert r.date == "2023-03-30"
    assert r.size_mb == 1.25 * 1024
    assert "RPG" in r.genre_tags


def test_yymmdd_date():
    r = parse_name("[261129][3D社保SLG官中][RJ01739734][Peach BumBum]暴君の玉座 917M")
    assert r.date == "2026-11-29"
    assert r.size_mb == 917
    assert any("3D" in t for t in r.genre_tags)


def test_date_prefix_no_bracket():
    r = parse_name("2023-8-29[社保RPG][おふろワークス]シエルと淫堕の魔窟")
    assert r.date == "2023-08-29"
    assert r.circle == "おふろワークス"


def test_tags_from_outside_brackets():
    r = parse_name("2026-11-15-3D社保SLG汉化-RJ01738056-へコバース]ヒプノワーカー 2.86")
    assert any("3D" in t for t in r.genre_tags)
    assert any("SLG" in t for t in r.genre_tags)


def test_size_mb():
    assert parse_name("[2023-10-3][像素社保ACT]モン娘征服記[280M]").size_mb == 280
    assert parse_name("[2026-2-14][RPG官中]降魔彩风 865M").size_mb == 865  # 括号外尾部体积也采信


def test_title_fallback():
    r = parse_name("A Lose Hero in the Castle of the Succubi")
    assert r.title == "A Lose Hero in the Castle of the Succubi"
    r2 = parse_name("MTool")
    assert r2.title


def test_code_only_bracket_not_circle():
    """[RJ01576207] 番号段不能当社团名（TCY 2026-11-29 最低限目录实测）。"""
    assert extract_circle("[RJ01576207]ふしだら幻想郷") == ""


def test_minimal_name():
    from tgl.core.parser import parse_name
    p = parse_name("RJ01576207")
    assert p.date == "" and p.circle == "" and p.codes_bracket == ""


def test_kana_circle_preferred():
    assert extract_circle("[2026-11-29][社保东方SLG官中][大アザラシ帝国]ふしだら幻想郷生活") == "大アザラシ帝国"


def test_circle_pick_empty_after_code_filter():
    """全部候选被番号过滤后必须返回空串而非 IndexError（TCY 实测首页 500 事故）。"""
    from tgl.core.parser import _circle_pick
    assert _circle_pick([]) == ""
    assert _circle_pick(["RJ01576207_2"]) == ""


def test_official_name_with_brackets_kept():
    """官方社团名自带括号必须原样保留（TCY 2026-11-29 指示勿误伤）。"""
    assert extract_circle("[Elithheart[エリスハート]]X") == "Elithheart[エリスハート]"


def test_numeric_circle_kept():
    """纯数字也可能是真社团名（369），不拦。"""
    assert extract_circle("[369]X") == "369"


def test_normalize_date_input_multi_format():
    """TCY 2026-12-03 FB2：多格式日期归一化为 YYYY-MM-DD（手写输入+目录名共用）。"""
    from tgl.core.parser import normalize_date_input as nd
    # 标准 / 单位数月日
    assert nd("2018-08-31") == "2018-08-31"
    assert nd("2018-8-31") == "2018-08-31"
    assert nd("2018-8-3") == "2018-08-03"
    # 点 / 斜杠分隔
    assert nd("2018.8.31") == "2018-08-31"
    assert nd("2018/8/31") == "2018-08-31"
    assert nd("2018/08/31") == "2018-08-31"
    # 8位紧凑 / 6位 YYMMDD
    assert nd("20180831") == "2018-08-31"
    assert nd("261129") == "2026-11-29"
    # 中文
    assert nd("2018年8月31日") == "2018-08-31"
    assert nd("2018年08月31日") == "2018-08-31"
    assert nd("2018 年 8 月 31 日") == "2018-08-31"
    # 全角数字
    assert nd("２０１８-８-３１") == "2018-08-31"
    # 不可见字符容错（零宽空格/BOM）
    assert nd("‎2018‎0‎8‎‎31") == "2018-08-31"  # TCY 实测含 LRM
    # 非法输入返回空
    assert nd("不是日期") == ""
    assert nd("2018-13-01") == ""   # 月>12
    assert nd("2018-00-01") == ""   # 月=0
    assert nd("") == ""
    assert nd("abc") == ""
