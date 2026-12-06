"""番号提取测试（覆盖 G 盘实测命名样本）。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tgl.core.codes import extract_codes, primary_code  # noqa: E402


def c(name):
    return extract_codes(name)


def test_rj_bracketed():
    r = c("[2023-10-14][RPG][官繁][RJ299002RJ305971RJ381409][Hoi Hoi Hoi]天堂地狱")
    assert r["dlsite"] == ["RJ299002", "RJ305971", "RJ381409"]


def test_rj_bare_in_name():
    r = c("2026-11-15-3D社保SLG汉化-RJ01738056-へコバース]ヒプノワーカー 2.86")
    assert r["dlsite"] == ["RJ01738056"]


def test_rj_multiple_plus():
    r = c("[2023-4-23][RPG][RJ305687+RJ411830][あせろら]寝取られ新妻モニカ")
    assert r["dlsite"] == ["RJ305687", "RJ411830"]


def test_rj_old_short_code():
    r = c("[像素RPG][RJ210330][みるきーうぇい]アイドル魔法剣士フィーリア")
    assert r["dlsite"] == ["RJ210330"]


def test_rg_ra():
    assert c("[2024-10-27][SLG官中步兵][RJ01074279]妖精调教仪式")["dlsite"] == ["RJ01074279"]
    assert c("[2024-11-17][RG06354][RPG][官中]柴油矿游戏合集")["dlsite"] == ["RG06354"]
    assert c("[2024-11-5][RG26644][RPG汉化]愚痴ヲタ畑游戏合集")["dlsite"] == ["RG26644"]
    assert c("[2026-10-15][社保RPG官中][RA26094052]罗尔迪亚之翼")["dlsite"] == ["RA26094052"]


def test_d_pro():
    r = c("[2026-9-11][SLG攀爬3D][d_682026][WHITE STUDIO]Her Body Climber 1.89G")
    assert r["pro"] == ["d_682026"] and r["dlsite"] == []


def test_steam():
    r = c("[2024-7-27][社保RPG][RJ01138218SteamApp_2652500][おふろワークス]サキと淫絡の坩堝")
    assert r["dlsite"] == ["RJ01138218"] and r["steam"] == ["2652500"]
    assert c("[2025-10-10][SteamApp_2739590]Mad Island")["steam"] == ["2739590"]
    assert c("[PZLSLG][Steam_2074890]少女妖精弹珠台")["steam"] == ["2074890"]
    assert c("[2026-7-11][RPG官中][3779570]天堂岛Haramase Island")["steam"] == ["3779570"]


def test_bare_number_fallback():
    r = c("[2026-10-15][社保RPG官中][1380070]Biggus Diccus Slaves of Rome")
    assert r["steam"] == ["1380070"]


def test_bracketed_appid_coexists_with_rj():
    """案例6：RJ 共存时仍识别括号内的 7 位 AppID，主码仍优先 RJ。"""
    r = c("[RJ01190055][4419990]勇者伊尔米娜英雄传0")
    assert r["dlsite"] == ["RJ01190055"]
    assert r["steam"] == ["4419990"]
    assert primary_code(r) == "RJ01190055"


def test_mixed_code_guards_against_version_and_pro_duplicates():
    """多平台共存不放松无括号/6位数字；d_ 数字不能重复进 Steam。"""
    assert c("[RJ01190055]游戏4419990")["steam"] == []
    assert c("[RJ01190055][123456]游戏")["steam"] == []
    assert c("[d_682026]Her Body Climber")["steam"] == []
    assert c("[261202][RJ01190055]同日游戏")["steam"] == []


def test_multiple_rj_does_not_create_steam_or_change_primary():
    """案例7：双 RJ 不应误显 Steam，主平台来源仍为 DLsite。"""
    r = c("[RJ01000001][RJ01000002]修道女ソフィーと魔女の呪い")
    assert r["steam"] == []
    assert primary_code(r) == "RJ01000001"


def test_no_code():
    r = c("2023-8-29[社保RPG][おふろワークス]シエルと淫堕の魔窟")
    assert r == {"dlsite": [], "pro": [], "steam": []}
    assert primary_code(r) is None


def test_primary_order():
    r = c("[RJ01138218SteamApp_2652500]混合")
    assert primary_code(r) == "RJ01138218"
    r2 = c("[Steam_2074890]弹珠台")
    assert primary_code(r2) == "steam:2074890"


def test_case_insensitive():
    assert c("[rj01074279]小写")["dlsite"] == ["RJ01074279"]
