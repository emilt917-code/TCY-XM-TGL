from tgl.core.game_folders import filter_game_folder, game_folder_tree
from tgl.core.scanner import ScanEntry
from tgl.web.app import create_app


def _games():
    return [{"path": "/library/A"}, {"path": "/library/A/B"}, {"path": "/library/C/D"}, {"path": "/outside/X"}]


def test_game_folder_tree_and_direct_recursive_boundary():
    roots = ["/library"]
    games = _games()
    tree = game_folder_tree(games, roots)
    assert tree[0]["count"] == 3
    assert [child["name"] for child in tree[0]["children"]] == ["A", "C"]
    assert tree[0]["children"][0]["count"] == 2
    assert [g["path"] for g in filter_game_folder(games, roots, "0:a", True)] == ["/library/A", "/library/A/B"]
    assert [g["path"] for g in filter_game_folder(games, roots, "0:a", False)] == ["/library/A"]
    assert [g["path"] for g in filter_game_folder(games, roots, "0:", True)] == ["/library/A", "/library/A/B", "/library/C/D"]
    assert filter_game_folder(games, roots, "0:", False) == []
    assert filter_game_folder(games, roots, "9:missing", True) == []
    assert game_folder_tree([{"path": "virtual"}], roots) == []


def _insert(db, path, title):
    folder = path.mkdir(parents=True)
    entry = ScanEntry(path=str(path), folder_name=path.name)
    entry.title = title
    entry.engine = "RPG"
    return db.upsert_from_scan(entry)


def test_game_wall_folder_navigation_preserves_scope_and_forms(tmp_path):
    root = tmp_path / "library"
    app = create_app(str(tmp_path / "wall.sqlite"), str(tmp_path / "settings.json"))
    app.config["SETTINGS"].update(scan_roots=[str(root)])
    db = app.config["DB"]
    _insert(db, root / "A", "A 标题")
    _insert(db, root / "A" / "B", "B 标题")
    _insert(db, root / "C" / "D", "D 标题")
    client = app.test_client()
    wall = client.get("/wall").get_data(as_text=True)
    assert 'id="game-organization-toggle"' in wall
    assert 'id="game-organization-panel"' in wall
    assert wall.count('class="folder-count"') >= 3
    recursive = client.get("/wall?folder=0:a&q=标题&sort=date:desc").get_data(as_text=True)
    assert "A 标题" in recursive and "B 标题" in recursive and "D 标题" not in recursive
    assert 'name="folder" value="0:a"' in recursive
    assert recursive.count('name="folder" value="0:a"') >= 2  # 搜索与筛选表单都保留
    direct = client.get("/wall?folder=0:a&recursive=0").get_data(as_text=True)
    assert "A 标题" in direct and "B 标题" not in direct and "D 标题" not in direct
    assert 'name="recursive" value="0"' in direct
    invalid = client.get("/wall?folder=99:missing").get_data(as_text=True)
    assert "没有符合筛选条件的游戏" in invalid
    assert client.get("/wall?folder=0:a&engine=RPG").status_code == 200
