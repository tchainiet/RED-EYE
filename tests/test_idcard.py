import io
import shutil

import pytest
from PIL import Image

from database.database import MIGRATIONS_DIR, Database
from services import application_service as svc
from services import branding as bsvc
from services import idcard
from services import identification_service as isvc
from services import photo_service as psvc
from services.application_service import ServiceError
from tests.test_verification import submitted
from ui import embeds

DATA = idcard.CardData(name="Ana Maria Cruz", email="ana@school.edu", id_no="RE-58372914", join_date="14 Dec 2026",
                       verified=True, title="THE RED PIN CLUB", role="Member")


def png_image(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


def template() -> Image.Image:
    return Image.open(idcard.CARD_DIR / "template.png").convert("RGB")


def region_differs(a: Image.Image, b: Image.Image, box) -> bool:
    return a.crop(box).tobytes() != b.crop(box).tobytes()


# ---------- rendering ----------
def test_card_has_template_size_and_every_field_filled():
    card = png_image(idcard.render_card(DATA, idcard.sample_photo()))
    base = template()
    assert card.size == base.size == (1011, 639)
    for name, box in {"title": (208, 44, 700, 100), "name": (146, 136, 500, 190), "role": (146, 192, 300, 226),
                      "photo": (639, 271, 944, 547), "barcode": (138, 466, 470, 558), "values": (285, 305, 620, 440)}.items():
        assert region_differs(card, base, box), name
    # the static labels from the template are untouched
    assert not region_differs(card, base, (146, 300, 262, 440))


def test_each_value_changes_the_card():
    base = idcard.render_card(DATA, idcard.sample_photo())
    for changes in ({"name": "Ben Lim"}, {"email": "ben@x.edu"}, {"id_no": "RE-11111111"}, {"join_date": "1 Jan 2027"},
                    {"verified": False}, {"title": "OTHER CLUB"}, {"role": "Officer"}):
        assert idcard.render_card(idcard.CardData(**{**DATA.__dict__, **changes}), idcard.sample_photo()) != base, changes


def test_barcode_matches_the_id_and_changes_with_it():
    base = template()
    a = png_image(idcard.render_card(DATA, None))
    b = png_image(idcard.render_card(idcard.CardData(**{**DATA.__dict__, "id_no": "RE-87654321"}), None))
    box = (138, 466, 470, 558)
    assert region_differs(a, base, box) and region_differs(a, b, box)
    dark = sum(1 for p in a.crop(box).getdata() if p[0] < 60)
    assert dark > 1500  # real bars were drawn
    assert idcard.barcode_modules("RE-58372914").startswith("11010")  # Code 128 start pattern


def test_long_text_is_shrunk_or_shortened_and_never_overflows_the_photo():
    long = idcard.CardData(name="X" * 90, email="a" * 120 + "@school.edu", id_no="RE-12345678", join_date="1 Jan 2027",
                           verified=False, title="Very Long Club Name " * 5, role="R" * 40)
    card = png_image(idcard.render_card(long, idcard.sample_photo()))
    base = template()
    assert not region_differs(card, base, (626, 300, 634, 440))  # nothing spills toward the photo frame
    assert not region_differs(card, base, (985, 130, 1011, 232))  # name stays inside the band
    assert idcard.render_card(long, None)


def test_short_single_word_title_and_missing_photo_work():
    one = idcard.CardData(**{**DATA.__dict__, "title": "RED"})
    assert idcard.render_card(one, None)
    with_photo = png_image(idcard.render_card(DATA, idcard.sample_photo()))
    without = png_image(idcard.render_card(DATA, None))
    assert region_differs(with_photo, without, (639, 271, 944, 547))


# ---------- photo handling ----------
def make_image(fmt="JPEG", size=(640, 480), mode="RGB", exif_orientation=None):
    img = Image.new(mode, size, (180, 90, 60) if mode == "RGB" else (180, 90, 60, 128))
    out = io.BytesIO()
    kwargs = {}
    if exif_orientation:
        exif = Image.Exif(); exif[0x0112] = exif_orientation; kwargs["exif"] = exif
    img.save(out, fmt, **kwargs)
    return out.getvalue()


def test_prepare_photo_accepts_jpeg_png_and_transparent_png():
    for raw in (make_image("JPEG"), make_image("PNG"), make_image("PNG", mode="RGBA")):
        out = Image.open(io.BytesIO(idcard.prepare_photo(raw)))
        assert out.format == "JPEG" and out.size == (640, 480)


def test_prepare_photo_straightens_phone_photos_and_limits_size():
    rotated = Image.open(io.BytesIO(idcard.prepare_photo(make_image("JPEG", (800, 400), exif_orientation=6))))
    assert rotated.size == (400, 800)
    big = Image.open(io.BytesIO(idcard.prepare_photo(make_image("JPEG", (3000, 2000)))))
    assert max(big.size) <= 1200


@pytest.mark.parametrize("raw", [b"hello this is not an image", b"", b"\xff\xd8\xff garbage", b"MZ\x90\x00 an exe file"])
def test_prepare_photo_rejects_non_images(raw):
    with pytest.raises(idcard.CardError):
        idcard.prepare_photo(raw)


def test_prepare_photo_rejects_tiny_and_huge_files():
    with pytest.raises(idcard.CardError):
        idcard.prepare_photo(make_image("JPEG", (100, 100)))
    with pytest.raises(idcard.CardError):
        idcard.prepare_photo(b"0" * (idcard.MAX_PHOTO_BYTES + 1))


def test_join_date_uses_philippine_time():
    assert idcard.join_date_text("2026-12-14T17:00:00+00:00") == "15 Dec 2026"  # 1 AM next day in Manila
    assert idcard.join_date_text("2026-12-14T03:40:00+00:00") == "14 Dec 2026"
    assert idcard.join_date_text(None) == "—"


# ---------- branding ----------
def test_defaults_and_changing_the_club_name(db):
    assert bsvc.club_name(db) == "The Red Pin Club" and bsvc.get(db, "card_title") == "THE RED PIN CLUB"
    bsvc.set_text(db, 900, "club_name", "Bosconian Ink")
    assert bsvc.club_name(db) == "Bosconian Ink" and bsvc.get(db, "card_title") == "BOSCONIAN INK"  # follows the name
    bsvc.set_text(db, 900, "card_title", "BOSCONIAN INK CLUB")
    bsvc.set_text(db, 900, "club_name", "Another Name")
    assert bsvc.get(db, "card_title") == "BOSCONIAN INK CLUB"  # an explicit card title is kept
    bsvc.set_text(db, 900, "card_title", "default")
    assert bsvc.get(db, "card_title") == "ANOTHER NAME"
    assert db.fetchone("SELECT COUNT(*) n FROM audit_logs WHERE event_type='settings_changed'")["n"] == 4


@pytest.mark.parametrize("key,value", [("club_name", ""), ("club_name", "x" * 61), ("club_name", "two\nlines"),
                                       ("card_role_label", "y" * 25), ("welcome_message", "z" * 1801), ("nonsense", "x")])
def test_bad_text_is_rejected(db, key, value):
    with pytest.raises(ServiceError):
        bsvc.set_text(db, 900, key, value)


def test_welcome_message_can_be_edited_and_uses_the_club_name(db):
    embeds.configure(db)
    try:
        default = embeds.welcome()
        assert "The Red Pin Club" in default.title and "school ID" not in default.description and "Reddie" not in default.description
        bsvc.set_text(db, 900, "welcome_title", "Hello from {club}!")
        bsvc.set_text(db, 900, "welcome_message", "Line one for {club}\nLine two")
        bsvc.set_text(db, 900, "club_name", "New Club")
        e = embeds.welcome()
        assert e.title == "Hello from New Club!" and e.description == "Line one for New Club\nLine two"
        assert embeds.base("x").footer.text == "RED EYE · New Club" and embeds.base("x").author.name == "RED EYE"
        bsvc.set_text(db, 900, "welcome_message", "reset")
        assert "New Club" in embeds.welcome().description
    finally:
        embeds.configure(None)


def test_no_message_mentions_the_mascot_or_school_id_photo(db):
    embeds.configure(db)
    try:
        app = submitted(db).application
        texts = [embeds.welcome().description, embeds.summary(app).description or "", embeds.review_embed(app).to_dict().__str__(),
                 embeds.student_status(app).to_dict().__str__()]
        assert not any("Reddie" in t or "school ID photo" in t or "/submitid" in t for t in texts)
        assert all(f.name != "School ID photo" for f in embeds.review_embed(app).fields)
    finally:
        embeds.configure(None)


# ---------- profile photos ----------
class FakeVault:
    def __init__(self):
        self.deleted = []

    def delete(self, name):
        self.deleted.append(name)


def admitted(db, user=111, values=None, path="a.enc"):
    app = submitted(db, user, values, path=path).application
    svc.approve(db, app["id"], 900)
    isvc.complete_admission(db, app["id"], user)
    return isvc.get_profile(db, user)


def test_saving_a_new_photo_returns_the_old_file_to_delete(db):
    sid = admitted(db)["student_id"]
    assert psvc.save_photo(db, sid, "p1.enc", "image/jpeg", 111) is None
    assert psvc.save_photo(db, sid, "p2.enc", "image/jpeg", 111) == "p1.enc"
    assert psvc.get_photo(db, sid)["local_path"] == "p2.enc"
    assert db.fetchone("SELECT COUNT(*) n FROM member_photos")["n"] == 1
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='profile_modified' AND details LIKE '%photo%'")


def test_photos_are_deleted_only_when_membership_ends(db):
    sid = admitted(db)["student_id"]
    psvc.save_photo(db, sid, "p1.enc", "image/jpeg", 111)
    vault = FakeVault()
    assert psvc.sweep_member_photos(db, vault) == 0  # active member keeps the photo
    with db.transaction() as c:
        c.execute("UPDATE students SET membership_status='suspended'")
    assert psvc.sweep_member_photos(db, vault) == 0  # suspended members keep it too
    with db.transaction() as c:
        c.execute("UPDATE students SET membership_status='inactive'")
    assert psvc.sweep_member_photos(db, vault) == 1 and vault.deleted == ["p1.enc"]
    assert psvc.get_photo(db, sid) is None
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='document_deleted' AND details LIKE '%profile photo%'")
    assert psvc.sweep_member_photos(db, vault) == 0


def test_card_profile_has_everything_the_card_needs(db):
    profile = admitted(db)
    assert profile["student_id"] and profile["red_eye_id"].startswith("RE-") and profile["issued_at"]
    assert (profile["full_name"], profile["school_email"], profile["membership_status"]) == ("Ana Cruz", "ana@school.edu", "active")


# ---------- the old school ID photos are purged ----------
def test_upgrade_marks_every_old_school_id_photo_for_deletion(tmp_path):
    old = tmp_path / "m"
    old.mkdir()
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if f.name < "005":
            shutil.copy(f, old / f.name)
    db = Database(tmp_path / "u.db", backup_dir=tmp_path / "b")
    db.connect(); db.migrate(old)
    with db.transaction() as c:
        c.execute("INSERT INTO applications(reference_number, discord_user_id, status, created_at, updated_at) VALUES('APP-OLD00001',1,'pending','t','t')")
        c.execute("INSERT INTO application_documents(application_id, uploaded_at, status, storage, local_path) VALUES(1,'t','stored','local','old.enc')")
    db.migrate()
    row = db.fetchone("SELECT delete_after FROM application_documents")
    assert row["delete_after"] and row["delete_after"] < "2001"  # due immediately, so the cleanup removes the file
    vault = FakeVault()
    assert svc.sweep_expired_documents(db, vault) == 1 and vault.deleted == ["old.enc"]
    db.close()
