"""Rezept generieren: read a recipe from a link or photos, write it in German, match ingredients."""

import io
import json

import httpx
import pytest
from PIL import Image

from koch_guru.services.generate import PreparedIngredient, PreparedRecipe, generate, prepare, readable_photo
from koch_guru.services.importer import ExtractedRecipe, RecipeDraft, RecipeImportError

KNOWN = ["Sojasauce", "Zwiebel", "Eier", "Salz", "Mehl 405"]


def prepared(*items, steps=("Tofu backen.",), portionen="2 Portionen"):
    return PreparedRecipe(
        zutaten=[PreparedIngredient(zeile=z, zutat=n, emoji=e, immer_da=s, gruppe=bool(rest and rest[0]))
                 for z, n, e, s, *rest in items],
        schritte=list(steps),
        portionen=portionen,
    )


class FakeLLM:
    def __init__(self, result, extracted=None):
        self.result, self.extracted = result, extracted
        self.calls = []
        self.requests = []

    async def structured(self, *, system, messages, output_type):
        self.calls.append(output_type)
        self.requests.append(messages[0]["content"])
        if output_type is PreparedRecipe:
            return self.result
        if output_type is ExtractedRecipe:
            return self.extracted
        raise AssertionError(output_type)


async def test_prepare_matches_ingredients_and_preselects():
    llm = FakeLLM(prepared(
        ("2 EL dunkle Sojasauce", "Sojasauce", "🥢", False),
        ("1 große Zwiebel", "Zwiebel", "🧅", False),
        ("2 Eier", "Ei", "🥚", False),
        ("200 g Pak Choi", "Pak Choi", "🥬", False),
        ("1 Prise Salz", "Salz", "🧂", True),
        ("500 g Mehl", "Weizenmehl", "🌾", False),
    ))
    draft = RecipeDraft(name="Tofu", url="https://example.com/tofu", ingredients=["x"], total_minutes=30)
    result = (await prepare(draft, llm, KNOWN, linked=["Zwiebel"])).as_json()
    rows = [(i["zutat"], i["status"], i["include"], i["amount"], i["name"]) for i in result["ingredients"]]
    assert rows == [
        ("Sojasauce", "existing", True, "2 EL", "dunkle Sojasauce"),
        ("Zwiebel", "linked", True, "1", "große Zwiebel"),
        ("Eier", "existing", True, "2", "Eier"),
        ("Pak Choi", "new", True, "200 g", "Pak Choi"),
        ("Salz", "existing", False, "1 Prise", "Salz"),
        ("Mehl 405", "existing", True, "500 g", "Mehl"),  # Weizenmehl is a Mehl
    ]
    assert result["servings"] == "2 Portionen" and result["minutes"] == 30
    assert result["steps"] == ["Tofu backen."]
    assert result["source"] == "https://example.com/tofu"


async def test_prepare_keeps_group_headings_unlinked():
    """Jamie Oliver lists "Pineapple salsa" and "Guacamole" between the ingredients."""
    llm = FakeLLM(prepared(
        ("4 große Weizentortillas", "Tortillas", "🫓", False),
        ("Für die Ananas-Salsa", "", "", False, True),
        ("½ TL schwarze Senfsaat", "Senfsaat", "🌱", False),
        ("Guacamole:", "", "", False, True),
    ))
    draft = RecipeDraft(name="Quesadillas", url="https://example.com/q", ingredients=["x"])
    result = (await prepare(draft, llm, KNOWN, linked=[])).as_json()
    rows = [(i["line"], i["status"], i["include"], i["name"]) for i in result["ingredients"]]
    assert rows == [
        ("4 große Weizentortillas", "new", True, "große Weizentortillas"),
        ("Für die Ananas-Salsa:", "group", False, "Für die Ananas-Salsa"),
        ("½ TL schwarze Senfsaat", "new", True, "schwarze Senfsaat"),
        ("Guacamole:", "group", False, "Guacamole"),
    ]


JSONLD_PAGE = """<html><head><script type="application/ld+json">
{"@type": "Recipe", "name": "Sticky Tofu", "recipeIngredient": ["300g firm tofu", "2 tbsp soy sauce"],
 "recipeInstructions": ["Bake the tofu.", "Add the sauce."], "recipeYield": "2",
 "image": "https://example.com/tofu.jpg"}
</script></head><body></body></html>"""


def http_with(routes):
    def handler(request):
        status, body, ctype = routes.get(str(request.url), (404, b"", "text/html"))
        return httpx.Response(status, content=body if isinstance(body, bytes) else body.encode(),
                              headers={"content-type": ctype})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_generate_from_link_with_jsonld_needs_one_model_call():
    http = http_with({"https://example.com/tofu": (200, JSONLD_PAGE, "text/html")})
    llm = FakeLLM(prepared(("300 g fester Tofu", "Tofu", "🧈", False), ("2 EL Sojasauce", "Sojasauce", "🥢", False),
                           steps=("Tofu backen.", "Soße dazugeben.")))
    result = await generate(link="https://example.com/tofu", notes="", photo_urls=[], http=http, llm=llm,
                            known=KNOWN, linked=[])
    assert llm.calls == [PreparedRecipe]
    assert result.image == "https://example.com/tofu.jpg"
    assert [i.line for i in result.ingredients] == ["300 g fester Tofu", "2 EL Sojasauce"]
    assert result.steps == ["Tofu backen.", "Soße dazugeben."]


NOTES = "Teig: 500 g Mehl, 1 Päckchen Hefe und 300 ml Wasser verkneten, eine Stunde gehen lassen. Dann backen."


def extracted(name="Fladenbrot", zutaten=("500 g Mehl",)):
    return ExtractedRecipe(ist_rezept=True, name=name, zutaten=list(zutaten), schritte=["Backen."],
                           portionen="", minuten=0, tags=[], emoji="🍞")


def picture(size=(40, 30), fmt="JPEG", mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, size, "tomato").save(out, fmt)
    return out.getvalue()


async def test_generate_from_photos_on_the_page():
    # Notion's storage does not always say what a file is; opening it is the test.
    http = http_with({"https://files.example/a.jpg": (200, picture(), "binary/octet-stream"),
                      "https://files.example/b.txt": (200, b"text", "text/plain")})
    llm = FakeLLM(prepared(("200 g Mehl", "Mehl", "🌾", False)), extracted=extracted())
    result = await generate(link=None, notes="", photo_urls=["https://files.example/a.jpg", "https://files.example/b.txt"],
                            http=http, llm=llm, known=KNOWN, linked=[])
    assert llm.calls == [ExtractedRecipe, PreparedRecipe]
    assert result.source == "Notizen" and result.url is None
    assert result.ingredients[0].existing == "Mehl 405"


async def test_link_without_recipe_falls_back_to_the_notes():
    short = http_with({"https://instagram.example/p/1": (200, "<html><body>Login</body></html>", "text/html")})
    llm = FakeLLM(prepared(("500 g Mehl", "Mehl", "🌾", False)), extracted=extracted())
    result = await generate(link="https://instagram.example/p/1", notes=NOTES, photo_urls=[], http=short, llm=llm,
                            known=KNOWN, linked=[])
    assert llm.calls == [ExtractedRecipe, PreparedRecipe]
    assert result.source == "Notizen"


async def test_generate_without_source_or_readable_page():
    llm = FakeLLM(prepared())
    with pytest.raises(RecipeImportError, match="weder einen Link"):
        await generate(link=None, notes="kurz", photo_urls=[], http=http_with({}), llm=llm, known=[], linked=[])
    short = http_with({"https://instagram.example/p/1": (200, "<html><body>Login</body></html>", "text/html")})
    with pytest.raises(RecipeImportError, match="kaum Text"):
        await generate(link="https://instagram.example/p/1", notes="", photo_urls=[], http=short, llm=llm,
                       known=[], linked=[])
    no_recipe = FakeLLM(prepared(), extracted=ExtractedRecipe(ist_rezept=False, name="", zutaten=[], schritte=[],
                                                              portionen="", minuten=0, tags=[], emoji=""))
    with pytest.raises(RecipeImportError, match="kein Rezept"):
        await generate(link=None, notes=NOTES, photo_urls=[], http=http_with({}), llm=no_recipe, known=[], linked=[])


async def test_prepare_suggests_an_aisle_for_new_ingredients_only():
    llm = FakeLLM(PreparedRecipe(zutaten=[
        PreparedIngredient(zeile="2 Pak Choi", zutat="Pak Choi", emoji="🥬", immer_da=False, abteilung="Gemüse"),
        PreparedIngredient(zeile="1 TL Kurkuma", zutat="Kurkuma", emoji="🫙", immer_da=False, abteilung="Gewürze"),
        PreparedIngredient(zeile="Tofu", zutat="Tofu", emoji="🧈", immer_da=False, abteilung="Kühlregal"),
    ], schritte=["Kochen."], portionen=""))
    draft = RecipeDraft(name="Bowl", url="https://example.com/b", ingredients=["x"])
    result = await prepare(draft, llm, [*KNOWN, "Kurkuma"], linked=[], aisles=("Gemüse", "Gewürze"))
    assert [(i.zutat, i.aisle) for i in result.ingredients] == [
        ("Pak Choi", "Gemüse"),
        ("Kurkuma", None),  # already in the database, keeps its own tags
        ("Tofu", None),  # not one of the tags
    ]
    assert "<abteilungen>\nGemüse\nGewürze\n</abteilungen>" in llm.requests[-1]


async def test_link_without_photo_in_the_recipe_data_uses_the_page_preview():
    import httpx

    from koch_guru.services.generate import read_from_link
    page = ('<html><head><meta property="og:image" content="https://example.com/dal.jpg">'
            '<script type="application/ld+json">{"@type": "Recipe", "name": "Dal", '
            '"recipeIngredient": ["500 g Kürbis"]}</script></head></html>')
    http = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text=page, headers={"content-type": "text/html"})))
    draft = await read_from_link("https://example.com/dal", http, llm=None)
    assert draft.image == "https://example.com/dal.jpg"


class NamingLLM:
    def __init__(self, fail=False):
        self.fail = fail
        self.requests = []

    async def structured(self, *, system, messages, output_type):
        from koch_guru.services.generate import NamedIngredient, NamedIngredients
        self.requests.append(messages[0]["content"])
        if self.fail:
            raise RuntimeError("down")
        return NamedIngredients(zutaten=[
            NamedIngredient(zeile="200 g rote Linsen", zutat="Rote Linsen", emoji="🫘", immer_da=False),
            NamedIngredient(zeile="1 Bund glatte Petersilie", zutat="Petersilie", emoji="🌿", immer_da=False,
                            abteilung="Gemüse"),
            NamedIngredient(zeile="Salz nach Geschmack", zutat="Salz", emoji="🧂", immer_da=True),
            NamedIngredient(zeile="2 EL Tahini", zutat="Tahin", emoji="🥣", immer_da=False, abteilung="Quatsch"),
        ])


async def test_new_ingredient_lines_are_named_for_linking():
    from koch_guru.services.generate import name_ingredients
    llm = NamingLLM()
    lines = ["200 g rote Linsen", "1 Bund glatte Petersilie", "Salz nach Geschmack", "2 EL Tahini"]
    items = await name_ingredients(lines, llm, known=["Rote Linsen", "Salz", "Tahin"], aisles=["Gemüse"])
    assert [(i.line, i.zutat, i.existing, i.include, i.aisle) for i in items] == [
        ("200 g rote Linsen", "Rote Linsen", "Rote Linsen", True, None),
        ("1 Bund glatte Petersilie", "Petersilie", None, True, "Gemüse"),
        ("Salz nach Geschmack", "Salz", "Salz", False, None),  # always at home
        ("2 EL Tahini", "Tahin", "Tahin", True, None),
    ]
    assert "<vorhandene_zutaten>" in llm.requests[0]


async def test_naming_without_model_matches_by_words():
    from koch_guru.services.generate import name_ingredients
    for llm in (None, NamingLLM(fail=True)):
        parsley, salt, lentils = await name_ingredients(
            ["1 Bund Petersilie", "Salz", "200 g rote Linsen"], llm, known=["Salz", "Rote Linsen"])
        assert (parsley.zutat, parsley.include, parsley.as_json()["status"]) == ("Petersilie", False, "new")
        assert (salt.existing, salt.include) == ("Salz", False)  # always at home
        assert (lentils.existing, lentils.include) == ("Rote Linsen", True)


def test_photos_are_made_readable_for_the_model():
    big, mime = readable_photo(picture((5000, 3000)))
    with Image.open(io.BytesIO(big)) as image:
        assert mime == "image/jpeg" and image.format == "JPEG" and image.size == (2000, 1200)
    with Image.open(io.BytesIO(readable_photo(picture((50, 50), "PNG", "RGBA"))[0])) as image:
        assert image.mode == "RGB"
    assert readable_photo(b"no picture") is None


def test_heic_from_an_iphone():
    pillow_heif = pytest.importorskip("pillow_heif")
    out = io.BytesIO()
    Image.new("RGB", (64, 48), "olive").save(out, "HEIF")
    assert pillow_heif and readable_photo(out.getvalue())[1] == "image/jpeg"


async def test_photos_that_cannot_be_opened_are_named():
    http = http_with({"https://files.example/a.heic": (200, b"broken", "image/heic"),
                      "https://files.example/b.jpg": (403, b"", "text/plain")})
    with pytest.raises(RecipeImportError, match="Fotos auf der Notion-Seite konnte ich nicht öffnen"):
        await generate(link=None, notes="", photo_urls=["https://files.example/a.heic", "https://files.example/b.jpg"],
                       http=http, llm=FakeLLM(prepared()), known=[], linked=[])
