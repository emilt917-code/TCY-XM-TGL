import hashlib

from PIL import Image

from tgl.core.video_info_poster import info_poster_path
from tgl.core.video_scanner import VideoEntry
from tgl.web.app import create_app


def _poster(tmp_path, name, size, provider="javbus"):
    folder = tmp_path / "tool" / "video_posters"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    image = Image.new("RGB", size, (180, 30, 30))
    if size[0] > size[1]:
        for x in range(size[0] // 2, size[0]):
            for y in range(size[1]):
                image.putpixel((x, y), (30, 30, 180))
    image.save(path, "JPEG")
    return path, {"id": 1, "poster_path": str(path), "poster_status": "ok",
                  "scrape_provider": provider}


def _data_file(tmp_path):
    return lambda name: str(tmp_path / "tool" / name)


def test_portrait_reused_and_javbus_right_half_preserved(tmp_path):
    portrait, video = _poster(tmp_path, "portrait.jpg", (400, 600))
    assert info_poster_path(video, _data_file(tmp_path)) == str(portrait)
    combined, video = _poster(tmp_path, "combined.jpg", (900, 600))
    before = hashlib.sha256(combined.read_bytes()).hexdigest()
    output = info_poster_path(video, _data_file(tmp_path))
    assert output and "front-right" in output and output != str(combined)
    with Image.open(output) as image:
        assert image.size == (600, 900)
        red, green, blue = image.getpixel((300, 450))
        assert blue > red and blue > green
    assert hashlib.sha256(combined.read_bytes()).hexdigest() == before


def test_other_landscapes_are_padded_not_guessed_or_cropped(tmp_path):
    for provider, name, size in (("javbus", "wide.jpg", (1600, 900)),
                                 ("tmdb_movie", "tmdb.jpg", (1200, 675))):
        source, video = _poster(tmp_path, name, size, provider)
        output = info_poster_path(video, _data_file(tmp_path))
        assert output and "padded" in output
        with Image.open(output) as image:
            assert image.size == (600, 900)
            left = image.getpixel((100, 450))
            right = image.getpixel((500, 450))
            assert left[0] > left[2] and right[2] > right[0]


def test_invalid_or_outside_poster_fails_closed(tmp_path):
    outside = tmp_path / "outside.jpg"
    Image.new("RGB", (20, 30)).save(outside, "JPEG")
    assert info_poster_path({"id": 1, "poster_path": str(outside), "poster_status": "ok"},
                            _data_file(tmp_path)) is None
    broken, video = _poster(tmp_path, "broken.jpg", (20, 30))
    broken.write_bytes(b"not an image")
    assert info_poster_path(video, _data_file(tmp_path)) is None


def test_info_cover_route_is_separate_from_wall_and_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("TGL_DATA_DIR", str(tmp_path / "tool"))
    app = create_app(str(tmp_path / "db.sqlite"), str(tmp_path / "settings.json"))
    media = tmp_path / "movie.mp4"
    media.write_bytes(b"video")
    vid = app.config["VIDEO_DB"].upsert(VideoEntry(path=str(media), folder_name=media.name,
                                                  title="电影", size_bytes=5, file_mtime=1))
    source, video = _poster(tmp_path, "combined.jpg", (900, 600))
    video["id"] = vid
    app.config["VIDEO_DB"].set_poster(vid, "ok", str(source), "https://example.invalid")
    client = app.test_client()
    wall = client.get(f"/video_cover/{vid}")
    info = client.get(f"/video_info_cover/{vid}")
    assert wall.status_code == info.status_code == 200 and wall.data != info.data
    page = client.get(f"/video/{vid}/info").get_data(as_text=True)
    assert f'src="/video_info_cover/{vid}"' in page
    app.config["VIDEO_DB"].set(vid, poster_status="error", poster_path="")
    fallback = client.get(f"/video_info_cover/{vid}", follow_redirects=False)
    assert fallback.status_code == 302 and f"/video_cover/{vid}?thumb=1" in fallback.location
