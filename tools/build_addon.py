# -*- coding: utf-8 -*-
"""Construtor e validador do pacote .nvda-addon do OpenCode NVDA.

Uso:
    python tools/build_addon.py

Valida a sintaxe do módulo, os valores de __gestures (sem prefixo script_ e
com método correspondente), o manifest e a codificação UTF-8 dos documentos,
e cria dist/opencodeNvda-2.2.0.nvda-addon.
"""

from pathlib import Path
import ast
import configparser
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "addon"
SOURCE = ADDON / "appModules" / "opencode-desktop.py"
MANIFEST = ADDON / "manifest.ini"
DOCS = [
    ADDON / "doc" / "readme.html",
    ADDON / "doc" / "pt_PT" / "readme.html",
    ADDON / "doc" / "en" / "readme.html",
    ADDON / "doc" / "es" / "readme.html",
]
OUTPUT_DIR = ROOT / "dist"
OUTPUT = OUTPUT_DIR / "opencodeNvda-2.2.0.nvda-addon"
LICENSE = ROOT / "LICENSE"

REQUIRED = {
    "LICENSE",
    "manifest.ini",
    "appModules/opencode-desktop.py",
    "doc/readme.html",
    "doc/pt_PT/readme.html",
    "doc/en/readme.html",
    "doc/es/readme.html",
}


def check_links(source_text):
    """Valida a sintaxe e os gestos declarados em __gestures.

    NVDA acrescenta o prefixo ``script_`` a cada valor de __gestures. Por isso
    o valor não pode começar por ``script_`` e tem de existir um método
    ``script_<valor>``. Termina com SystemExit se algo estiver errado.
    """
    try:
        tree = ast.parse(source_text)
    except SyntaxError as error:
        raise SystemExit("Erro de sintaxe no módulo: %s" % error)
    scripts = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("script_")
    }
    found = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if not (isinstance(target, ast.Name) and target.id == "__gestures"):
                continue
            found = True
            try:
                mapping = ast.literal_eval(node.value)
            except Exception as error:
                raise SystemExit("__gestures não é um literal avaliável: %s" % error)
            if not isinstance(mapping, dict):
                raise SystemExit("__gestures tem de ser um dicionário")
            for gesture, action in mapping.items():
                if not isinstance(action, str):
                    raise SystemExit("Gesto %r com ação não textual: %r" % (gesture, action))
                if action.startswith("script_"):
                    raise SystemExit(
                        "Gesto %r usa prefixo script_ indevido: %r" % (gesture, action)
                    )
                method = "script_" + action
                if method not in scripts:
                    raise SystemExit(
                        "Gesto %r aponta para método inexistente: %s" % (gesture, method)
                    )
    if not found:
        raise SystemExit("Não foi encontrada a tabela __gestures")
    return True


def check_text_file(path, required_tokens=()):
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise SystemExit("Ficheiro não é UTF-8 válido: %s (%s)" % (path, error))
    if "\ufffd" in text:
        raise SystemExit("Carácter de substituição encontrado em %s" % path)
    for token in required_tokens:
        if token not in text:
            raise SystemExit("Texto obrigatório %r em falta em %s" % (token, path))
    return text


def check_manifest():
    parser = configparser.ConfigParser(interpolation=None)
    with MANIFEST.open("r", encoding="utf-8") as stream:
        text = stream.read()
    if "\ufffd" in text:
        raise SystemExit("Carácter de substituição no manifest")
    # O manifest do NVDA não usa cabeçalho de secção; aceitamos ambos os casos.
    if not any(line.strip().startswith("[") for line in text.splitlines()):
        text = "[addon]\n" + text
    try:
        parser.read_string(text)
    except configparser.Error as error:
        raise SystemExit("Manifest inválido: %s" % error)
    if not parser.has_section("addon"):
        raise SystemExit("manifest.ini sem secção [addon]")
    values = dict(parser.items("addon"))
    if values.get("author") != "Jorge Amaral":
        raise SystemExit("Autor do manifest tem de ser exatamente 'Jorge Amaral'")
    if not values.get("version"):
        raise SystemExit("Versão em falta no manifest")
    if "UIA" not in (values.get("description", "") + values.get("summary", "")):
        raise SystemExit("O manifest deve mencionar UIA")
    for key, value in values.items():
        if "\ufffd" in value:
            raise SystemExit("Carácter de substituição no manifest (%s)" % key)
    return values


def main():
    source_text = SOURCE.read_text(encoding="utf-8")
    check_links(source_text)
    values = check_manifest()
    for path in DOCS:
        tokens = ("Alt+1", "Alt+C", "UIA", "API") if path.exists() else ()
        check_text_file(path, tokens)
    if not LICENSE.is_file():
        raise SystemExit("LICENSE em falta")

    OUTPUT_DIR.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUTPUT, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(LICENSE, "LICENSE")
        archive.write(MANIFEST, "manifest.ini")
        archive.write(SOURCE, "appModules/opencode-desktop.py")
        for doc in sorted((ADDON / "doc").rglob("*")):
            if doc.is_file():
                archive.write(doc, doc.relative_to(ADDON).as_posix())

    with zipfile.ZipFile(OUTPUT, "r") as archive:
        names = set(archive.namelist())
        missing = REQUIRED - names
        if missing:
            raise SystemExit("Ficheiros obrigatórios em falta: %s" % sorted(missing))
        bad = archive.testzip()
        if bad:
            raise SystemExit("Membro corrompido no pacote: %s" % bad)

    print("Package created: %s" % OUTPUT)
    print("Version: %s" % values.get("version"))
    print("Author: %s" % values.get("author"))
    print("Size: %d bytes" % OUTPUT.stat().st_size)
    print("Python syntax and gestures: OK")
    print("Package integrity: OK")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as error:
        raise SystemExit("Falha ao construir o pacote: %s" % error)
