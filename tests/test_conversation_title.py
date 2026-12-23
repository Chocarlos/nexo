from __future__ import annotations

import unicodedata

import pytest

from nexo.conversation_scope import DEFAULT_CONVERSATION_TITLE, MAX_CONVERSATION_TITLE_CHARS
from nexo.conversation_title import ConversationTitleService, fallback_title, normalize_conversation_title


class _LocalGenerator:
    local_only = True

    def __init__(self, result: str = "Titulo local") -> None:
        self.result = result
        self.messages: list[str] = []

    def generate_title(self, first_message: str) -> str:
        self.messages.append(first_message)
        return self.result


class _FailingGenerator:
    local_only = True

    def generate_title(self, first_message: str) -> str:
        raise RuntimeError(first_message)


class _UntrustedGenerator:
    local_only = False

    def generate_title(self, first_message: str) -> str:
        raise AssertionError(first_message)


def test_injected_local_generator_receives_first_message() -> None:
    generator = _LocalGenerator("  Analiza   la migracion  ")
    service = ConversationTitleService(generator)

    title = service.generate("Revisa scope v2")

    assert title == "Analiza la migracion"
    assert generator.messages == ["Revisa scope v2"]


def test_missing_or_untrusted_generator_uses_stable_fallback() -> None:
    message = "  Corrige\n\nla persistencia del catalogo  "

    assert ConversationTitleService().generate(message) == "Corrige la persistencia del catalogo"
    assert ConversationTitleService(_UntrustedGenerator()).generate(message) == fallback_title(message)


def test_generator_failure_or_empty_output_uses_fallback() -> None:
    message = "Primer mensaje estable"

    assert ConversationTitleService(_FailingGenerator()).generate(message) == message
    assert ConversationTitleService(_LocalGenerator("\x00\n")).generate(message) == message


def test_fallback_is_bounded_and_empty_message_uses_placeholder() -> None:
    title = fallback_title("palabra " * 100)

    assert len(title) <= MAX_CONVERSATION_TITLE_CHARS
    assert title.endswith("...")
    assert fallback_title("") == DEFAULT_CONVERSATION_TITLE


def test_title_redacts_secrets_and_absolute_paths() -> None:
    service = ConversationTitleService(
        _LocalGenerator("Arregla C:\\Users\\ana\\secreto.py con api_key=sk-test-12345678901234567890")
    )

    title = service.generate("mensaje")

    assert "C:\\Users" not in title
    assert "sk-test" not in title
    assert "[ruta]" in title


def test_fallback_is_deterministic_for_unicode_message() -> None:
    message = "Diagnostica el arbol de conversacion con contexto local"

    assert fallback_title(message) == fallback_title(message)


def test_title_redacts_quoted_and_unquoted_paths_with_spaces() -> None:
    values = (
        'Revisa "C:\\Users\\Jane Doe\\secret project\\key.txt" ahora',
        "Revisa C:\\Users\\Jane Doe\\secret project\\key.txt ahora",
        "Revisa '/home/jane doe/secret project/key.txt' ahora",
        "Revisa /home/jane doe/secret project/key.txt ahora",
    )

    for value in values:
        title = normalize_conversation_title(value)
        assert "Jane Doe" not in title
        assert "jane doe" not in title
        assert "secret project" not in title
        assert "key.txt" not in title
        assert "[ruta]" in title

    assert normalize_conversation_title("Analiza palabras con espacios normales") == (
        "Analiza palabras con espacios normales"
    )


@pytest.mark.parametrize(
    "value",
    [
        r"C:\Users\Jane Doe\Secret Project",
        "/home/jane doe/Secret Project",
        r"C:\Users\Jane Doe\Project - Archive\Secret",
        "/home/jane doe/Last, First/Secret Project",
        "C\u202e:\\Users\\Jane Doe\\Secret Project\\key.txt",
        r"\\fileserver\Shared Folder\Secret Project",
    ],
)
def test_title_redacts_complete_absolute_paths_with_spaces_and_no_extension(value: str) -> None:
    assert normalize_conversation_title(value) == "[ruta]"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('Revisa "C:\\Users\\Jane Doe\\Secret Project" ahora', "Revisa [ruta] ahora"),
        (r"Revisa (C:\Users\Jane Doe\Secret Project) ahora", "Revisa ([ruta]) ahora"),
        ("Revisa </home/jane doe/Secret Project> ahora", "Revisa <[ruta]> ahora"),
        (r'Revisa "\\fileserver\Shared Folder\Secret Project" ahora', "Revisa [ruta] ahora"),
        (r"Revisa \\fileserver\Shared Folder\Secret Project | luego", "Revisa [ruta] | luego"),
        (r"Revisa (C:\Users\Jane (Admin)\Secret Project) ahora", "Revisa ([ruta]) ahora"),
        (r"Revisa [C:\Users\Jane [Admin]\Secret Project] ahora", "Revisa [[ruta]] ahora"),
    ],
)
def test_title_redacts_quoted_and_delimited_absolute_path_segments(value: str, expected: str) -> None:
    assert normalize_conversation_title(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (r"Revisa C:\Users\Jane Doe\Secret Project, luego", "Revisa [ruta], luego"),
        (r"Revisa C:\Users\Jane Doe\Secret Project - luego", "Revisa [ruta] - luego"),
        ("Revisa /home/jane doe/Secret Project, luego", "Revisa [ruta], luego"),
        (r"Revisa \\fileserver\Shared Folder\Secret Project -> luego", "Revisa [ruta] -> luego"),
        (r"Revisa C:\Users\Jane,Doe\Secret Project, luego", "Revisa [ruta], luego"),
        ("Revisa /home/jane,doe/Secret Project, luego", "Revisa [ruta], luego"),
        (r"Revisa C:\Users\Jane Doe\Secret - Project - luego", "Revisa [ruta] - luego"),
    ],
)
def test_title_redacts_absolute_paths_before_common_delimiters(value: str, expected: str) -> None:
    assert normalize_conversation_title(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (r"Analiza C:\Users\ExampleUser\New Project\secret folder", "Analiza [ruta]"),
        ("Analiza /home/exampleuser/New Project/secret folder", "Analiza [ruta]"),
        (r"Abre \\server\share\New Project\secret folder", "Abre [ruta]"),
    ],
)
def test_title_redacts_root_absolute_paths_through_end_of_title(value: str, expected: str) -> None:
    assert normalize_conversation_title(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        r"Analiza C:\Users\ExampleUser\New Project\secret folder\notes.txt",
        r"Analiza C:\Users\ExampleUser\New Project\secret folder\archive",
        "Analiza /home/exampleuser/New Project/secret folder/notes.txt",
        "Analiza /home/exampleuser/New Project/secret folder/archive",
        r"Abre \\server\share\New Project\secret folder\notes.txt",
        r"Abre \\server\share\New Project\secret folder\archive",
    ],
)
def test_title_redacts_trailing_absolute_file_and_folder_variants(value: str) -> None:
    prefix = "Analiza " if value.startswith("Analiza ") else "Abre "
    assert normalize_conversation_title(value) == f"{prefix}[ruta]"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Analiza C\u202e:\\Users\\ExampleUser\\New Project\\secret folder", "Analiza [ruta]"),
        ("Analiza C\n:\\Users\\ExampleUser\\New Project\\secret folder", "Analiza [ruta]"),
        ("Analiza /\u202ehome/exampleuser/New Project/secret folder", "Analiza [ruta]"),
        ("Analiza /\nhome/exampleuser/New Project/secret folder", "Analiza [ruta]"),
        ("Abre \\\u202e\\server\\share\\New Project\\secret folder", "Abre [ruta]"),
        ("Abre \\\n\\server\\share\\New Project\\secret folder", "Abre [ruta]"),
    ],
)
def test_controls_cannot_obfuscate_a_trailing_absolute_path(value: str, expected: str) -> None:
    assert normalize_conversation_title(value) == expected


def test_trailing_absolute_path_with_unmarked_prose_fails_closed() -> None:
    value = r"Analiza C:\Users\ExampleUser\New Project\secret folder y resume el resultado"

    assert normalize_conversation_title(value) == "Analiza [ruta]"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Abre //server/share/New Project/secret folder", "Abre [ruta]"),
        ("Abre //home/exampleuser/New Project/secret folder", "Abre [ruta]"),
        ('Abre "//server/share/New Project/secret folder" ahora', "Abre [ruta] ahora"),
        ("Abre (//server/share/New Project/secret folder) ahora", "Abre ([ruta]) ahora"),
        (r"Abre \\?\C:\Users\ExampleUser\New Project\secret folder", "Abre [ruta]"),
        (r"Abre \\?\UNC\server\share\New Project\secret folder", "Abre [ruta]"),
        ("Abre //?/C:/Users/ExampleUser/New Project/secret folder", "Abre [ruta]"),
        ("Abre //?/UNC/server/share/New Project/secret folder", "Abre [ruta]"),
        (r"Abre \\?\GLOBALROOT\Device\HarddiskVolume1\New Project", "Abre [ruta]"),
        (r"Abre \\?\Volume{12345678-1234-1234-1234-123456789abc}\New Project", "Abre [ruta]"),
        ("Abre ///server/share/New Project/secret folder", "Abre [ruta]"),
        (r"Abre \\\server\share\New Project\secret folder", "Abre [ruta]"),
    ],
)
def test_title_redacts_forward_unc_and_windows_namespace_paths(value: str, expected: str) -> None:
    assert normalize_conversation_title(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Visita file:///C:/Users/ExampleUser/New Project", "Visita [ruta]"),
        ("Visita file://server/share/New Project", "Visita [ruta]"),
        ("Abre file:///home/exampleuser/New Project", "Abre [ruta]"),
        ("Visita file:/home/exampleuser/New Project", "Visita [ruta]"),
        ("Visita file:C:/Users/ExampleUser/New Project", "Visita [ruta]"),
        ("Visita FILE:///C:/Users/ExampleUser/New Project", "Visita [ruta]"),
        (r"Visita file:\\\C:\Users\ExampleUser\New Project", "Visita [ruta]"),
        ("Visita file:%2F%2F%2FC:%2FUsers%2FExampleUser%2FNew%20Project", "Visita [ruta]"),
        ("Visita file%3A%2F%2F%2FC%3A%2FUsers%2FExampleUser%2FSecret", "Visita [ruta]"),
        ('Visita "file:///C:/Users/ExampleUser/New Project" ahora', "Visita [ruta] ahora"),
        ("Visita file:///home/exampleuser/New Project | luego", "Visita [ruta] | luego"),
        ("Visita f\u202eile:///C:/Users/ExampleUser/New Project", "Visita [ruta]"),
        ("Visita f\ni\tl\re:///C:/Users/ExampleUser/New Project", "Visita [ruta]"),
        ("Visita.file:///C:/Users/ExampleUser/New Project", "Visita.[ruta]"),
        ("Visita-file:///C:/Users/ExampleUser/New Project", "Visita-[ruta]"),
        ("Visita+file:///C:/Users/ExampleUser/New Project", "Visita+[ruta]"),
        ("-file:///C:/Users/ExampleUser/New Project", "[ruta]"),
        ("Visita https://example.test/?next=file:///C:/Users/ExampleUser", "Visita https://example.test/?next=[ruta]"),
    ],
)
def test_title_redacts_file_uri_variants_fail_closed(value: str, expected: str) -> None:
    assert normalize_conversation_title(value) == expected


def test_http_url_protection_does_not_hide_a_later_local_path() -> None:
    value = r"Visita https://example.test y abre C:\Users\ExampleUser\New Project"

    assert normalize_conversation_title(value) == "Visita https://example.test y abre [ruta]"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (r"Visita https://example.test|C:\Users\ExampleUser\New Project", "Visita https://example.test|[ruta]"),
        (r"Visita https://example.test;C:\Users\ExampleUser\New Project", "Visita https://example.test;[ruta]"),
        (r"Visita (https://example.test)C:\Users\ExampleUser\New Project", "Visita (https://example.test)[ruta]"),
        (r"Visita https://example.test|\\server\share\New Project", "Visita https://example.test|[ruta]"),
        ("Visita https://example.test|/home/exampleuser/New Project", "Visita https://example.test|[ruta]"),
        (r"Visita https://example.test\C:\Users\ExampleUser\New Project", r"Visita https://example.test\[ruta]"),
    ],
)
def test_http_url_protection_stops_before_local_path_delimiters(value: str, expected: str) -> None:
    assert normalize_conversation_title(value) == expected


@pytest.mark.parametrize(
    "separator",
    [":", "-", ".", "+"],
)
def test_title_redacts_trailing_absolute_paths_after_punctuation(separator: str) -> None:
    drive = rf"Analiza{separator}C:\Users\ExampleUser\New Project\secret folder"
    posix = f"Analiza{separator}/home/exampleuser/New Project/secret folder"

    assert normalize_conversation_title(drive) == f"Analiza{separator}[ruta]"
    assert normalize_conversation_title(posix) == f"Analiza{separator}[ruta]"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (r"""Revisa "C:\Users\Jane Doe\O'Brien Secret" ahora""", "Revisa [ruta] ahora"),
        ("/home/o'brien/Secret Project", "[ruta]"),
        ("/workspace/jane doe/Secret Project", "[ruta]"),
        ('Revisa "/workspace/jane doe/Secret Project" ahora', "Revisa [ruta] ahora"),
        ("Revisa </workspace/jane doe/Secret Project> ahora", "Revisa <[ruta]> ahora"),
    ],
)
def test_title_redacts_unambiguous_posix_and_apostrophe_paths(value: str, expected: str) -> None:
    assert normalize_conversation_title(value) == expected


@pytest.mark.parametrize(
    "path",
    [
        "/workspace",
        "/root",
        "/usr",
        "/data",
        "/repo",
        "/secret",
        "/bin",
        "/custom-root",
    ],
)
def test_title_redacts_terminal_single_segment_posix_roots(path: str) -> None:
    assert normalize_conversation_title(path) == "[ruta]"
    assert normalize_conversation_title(f"Abre {path}") == "Abre [ruta]"


@pytest.mark.parametrize(
    "value",
    [
        r"Compara foo\bar con baz\qux sin rutas absolutas",
        r"La secuencia C: no es una ruta",
        r"El texto \\servidor no tiene recurso compartido",
        "Visita https://home/docs/test",
        "Visita https://home/docs/test.txt",
        "Visita https://example.test/C:/Users/ExampleUser/New Project",
        "Visita https://example.test/-/home/exampleuser/New Project",
        "Visita https://example.test/./home/exampleuser/New Project",
        "Visita https://example.test/-//server/share/New Project",
        "Visita https://example.test/-C:/Users/ExampleUser/New Project",
        "Visita.https://example.test/-/home/exampleuser/New Project",
        "Visita-https://example.test/-/home/exampleuser/New Project",
        "Visita+https://example.test/-/home/exampleuser/New Project",
        r"fooC:\bar\baz natural",
        r"Regex foo\\\\bar\\baz conserva",
        "/help",
        "/status",
        "/",
        "/ una frase natural",
        r"Analiza docs\relativo\New Project\secret folder",
        "Analiza docs/relativo/New Project/secret folder",
    ],
)
def test_title_preserves_natural_backslash_text_that_is_not_an_absolute_path(value: str) -> None:
    assert normalize_conversation_title(value) == value


@pytest.mark.parametrize(
    "value",
    [
        "Visita h\nttps://example.test/-/home/exampleuser/New Project",
        "Visita h\u202ettps://example.test/-/home/exampleuser/New Project",
    ],
)
def test_http_url_controls_are_removed_without_exposing_path_fragments(value: str) -> None:
    assert normalize_conversation_title(value) == "Visita https://example.test/-/home/exampleuser/New Project"


def test_format_controls_cannot_obfuscate_absolute_path_prefixes_or_separators() -> None:
    controls = tuple(chr(codepoint) for codepoint in range(0x110000) if unicodedata.category(chr(codepoint)) == "Cf")
    templates = (
        "C{control}:\\Users\\Jane Doe\\Secret Project",
        "C:{control}\\Users\\Jane Doe\\Secret Project",
        "C:\\{control}Users\\Jane Doe\\Secret Project",
        "/{control}home/jane doe/Secret Project",
        "/home{control}/jane doe/Secret Project",
        "\\{control}\\fileserver\\Shared Folder\\Secret Project",
    )

    for control in controls:
        for template in templates:
            assert normalize_conversation_title(template.format(control=control)) == "[ruta]"


@pytest.mark.parametrize(
    "value",
    [
        "C\x00:\\Users\\Jane Doe\\Secret Project",
        "C\n:\\Users\\Jane Doe\\Secret Project",
        "C:\t\\Users\\Jane Doe\\Secret Project",
        "/\nhome/jane doe/Secret Project",
        "/home\t/jane doe/Secret Project",
        "\\\n\\fileserver\\Shared Folder\\Secret Project",
    ],
)
def test_control_characters_cannot_create_an_absolute_path_evasion(value: str) -> None:
    assert normalize_conversation_title(value) == "[ruta]"


def test_whitespace_controls_remain_word_boundaries_in_natural_text() -> None:
    assert normalize_conversation_title("Linea uno\nLinea dos\tfinal") == "Linea uno Linea dos final"


def test_whitespace_control_cannot_obfuscate_a_secret_assignment() -> None:
    title = normalize_conversation_title("api\n_key=short-sensitive")

    assert "short-sensitive" not in title
    assert title == "api_key=[REDACTED]"


def test_generated_and_renamed_titles_remove_unicode_control_categories(tmp_path) -> None:
    service = ConversationTitleService(_LocalGenerator("Reporte\u202egnirts.txt\u200b final\x00"))

    assert service.generate("mensaje") == "Reportegnirts.txt final"

    from nexo.conversation_catalog import ConversationCatalog
    from nexo.conversation_scope import ConversationScopeStore

    catalog = ConversationCatalog(ConversationScopeStore(tmp_path / "data"))
    catalog.create("unicode-title")
    renamed = catalog.rename("unicode-title", "Titulo\u202e oculto\u200b visible\x07")

    assert renamed.title == "Titulo oculto visible"
    path_renamed = catalog.rename(
        "unicode-title",
        "C\u202e:\\Users\\Jane Doe\\Secret Project",
    )
    assert path_renamed.title == "[ruta]"
    for path in (
        r"C:\Users\Jane Doe\Secret Project",
        "/home/jane doe/Secret Project",
        "/workspace/jane doe/Secret Project",
        "/home/o'brien/Secret Project",
        r"\\fileserver\Shared Folder\Secret Project",
    ):
        assert catalog.rename("unicode-title", path).title == "[ruta]"
    natural = r"Compara foo\bar con baz\qux sin rutas absolutas"
    assert catalog.rename("unicode-title", natural).title == natural
    assert catalog.rename("unicode-title", "/help").title == "/help"
    redacted = normalize_conversation_title("api\u202e_key=sk-test-12345678901234567890")
    assert "sk-test" not in redacted
