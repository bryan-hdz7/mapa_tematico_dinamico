#!/usr/bin/env python3
"""Procesa las trazas GPX de OSMTracker y genera los GeoJSON que consume el mapa.

Qué hace:
  1. Busca archivos .gpx y .zip (OSMTracker sube un zip con el GPX y las fotos/audios)
     en todo el repositorio, excepto docs/, .github/ y .git/.
  2. Extrae waypoints (puntos), trazas (recorridos) y referencias a multimedia.
  3. Copia fotos y audios a docs/media/<id_traza>/.
  4. Regenera por completo docs/data/puntos.geojson, docs/data/trazas.geojson
     y docs/data/resumen.json (así no se duplican datos entre ejecuciones).

Solo usa la biblioteca estándar de Python.
"""
import hashlib
import json
import re
import shutil
import tempfile
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
DOCS = RAIZ / "docs"
DATOS = DOCS / "data"
MEDIA = DOCS / "media"
IGNORAR = {".git", ".github", "docs", "node_modules"}
MAX_PUNTOS_TRAZA = 1500  # se reduce la cantidad de puntos de trazas muy largas

EXT_FOTO = {".jpg", ".jpeg", ".png", ".webp"}
EXT_AUDIO = {".3gp", ".3gpp", ".mp3", ".m4a", ".mp4", ".wav", ".ogg", ".aac"}

# Categoría de cada punto según palabras clave de la etiqueta del botón.
CATEGORIAS_PUNTO = [
    ("servicios", ["cancha", "ducha", "pila", "agua", "tubo", "entrada", "parqueo", "hidrante"]),
    ("mobiliario", ["banca", "basurero", "poste", "luz", "arbol", "paso", "peatonal"]),
]
# Categoría de cada traza según palabras clave del nombre del archivo o de la traza.
CATEGORIAS_TRAZA = [
    ("accesibilidad", ["acces", "rampa"]),
    ("seguridad", ["segur", "riesgo", "oscur"]),
    ("servicios", ["servicio", "cancha", "ducha"]),
    ("mobiliario", ["mobil", "banca", "basurero"]),
]


def normalizar(texto):
    texto = unicodedata.normalize("NFD", texto or "")
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    return texto.lower()


def categoria(texto, tabla, defecto):
    t = normalizar(texto)
    for nombre, claves in tabla:
        if any(c in t for c in claves):
            return nombre
    return defecto


def local(tag):
    return tag.rsplit("}", 1)[-1]


def hijos(elem, nombre):
    return [h for h in elem if local(h.tag) == nombre]


def texto_hijo(elem, nombre):
    for h in hijos(elem, nombre):
        return (h.text or "").strip()
    return ""


def parsear_fecha(s):
    if not s:
        return None
    s = s.strip().replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        s2 = re.sub(r"\.\d+", "", s)
        try:
            d = datetime.fromisoformat(s2)
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else None


def id_corto(texto):
    return hashlib.sha1(texto.encode("utf-8")).hexdigest()[:10]


def reducir(coords):
    if len(coords) <= MAX_PUNTOS_TRAZA:
        return coords
    paso = -(-len(coords) // MAX_PUNTOS_TRAZA)
    out = coords[::paso]
    if out[-1] != coords[-1]:
        out.append(coords[-1])
    return out


def indexar_archivos(carpeta):
    """nombre de archivo -> ruta, para ubicar fotos/audios referenciados en el GPX."""
    indice = {}
    for p in carpeta.rglob("*"):
        if p.is_file():
            indice.setdefault(p.name, p)
    return indice


def procesar_gpx(ruta, rel, indice, autor, puntos, trazas):
    try:
        raiz = ET.parse(ruta).getroot()
    except ET.ParseError as e:
        print(f"  ! GPX inválido, se omite: {rel} ({e})")
        return
    tid = id_corto(rel)
    nombre_archivo = Path(rel).stem

    # --- trazas ---
    fechas = []
    lineas = []
    nombre_traza = ""
    for trk in hijos(raiz, "trk"):
        nombre_traza = nombre_traza or texto_hijo(trk, "name")
        for seg in hijos(trk, "trkseg"):
            coords = []
            for pt in hijos(seg, "trkpt"):
                try:
                    lat, lon = float(pt.get("lat")), float(pt.get("lon"))
                except (TypeError, ValueError):
                    continue
                coords.append([round(lon, 6), round(lat, 6)])
                f = parsear_fecha(texto_hijo(pt, "time"))
                if f:
                    fechas.append(f)
            if len(coords) >= 2:
                lineas.append(reducir(coords))

    # --- waypoints ---
    nuevos = []
    for wpt in hijos(raiz, "wpt"):
        try:
            lat, lon = float(wpt.get("lat")), float(wpt.get("lon"))
        except (TypeError, ValueError):
            continue
        nombre = texto_hijo(wpt, "name") or "Punto"
        desc = texto_hijo(wpt, "desc")
        f = parsear_fecha(texto_hijo(wpt, "time"))
        if f:
            fechas.append(f)
        fotos, audios = [], []
        for link in hijos(wpt, "link"):
            href = (link.get("href") or "").strip()
            if not href:
                continue
            base = Path(href).name
            ext = Path(base).suffix.lower()
            origen = indice.get(base)
            if not origen:
                continue
            destino = MEDIA / tid / base
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origen, destino)
            url = f"media/{tid}/{base}"
            if ext in EXT_FOTO:
                fotos.append(url)
            elif ext in EXT_AUDIO:
                audios.append(url)
        nuevos.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
            "properties": {
                "nombre": nombre,
                "descripcion": desc,
                "categoria": categoria(nombre, CATEGORIAS_PUNTO, "otro"),
                "fecha": iso(f),
                "traza": tid,
                "autor": autor,
                "fotos": fotos,
                "audios": audios,
            },
        })

    fecha_traza = min(fechas) if fechas else datetime.fromtimestamp(ruta.stat().st_mtime, timezone.utc)
    for n in nuevos:
        if not n["properties"]["fecha"]:
            n["properties"]["fecha"] = iso(fecha_traza)
    puntos.extend(nuevos)

    if lineas:
        trazas.append({
            "type": "Feature",
            "geometry": {"type": "MultiLineString", "coordinates": lineas},
            "properties": {
                "id": tid,
                "nombre": nombre_traza or nombre_archivo,
                "archivo": nombre_archivo,
                "categoria": categoria(f"{nombre_archivo} {nombre_traza}", CATEGORIAS_TRAZA, "recorrido"),
                "fecha": iso(fecha_traza),
                "autor": autor,
                "puntos": len(nuevos),
            },
        })
    print(f"  + {rel}: {sum(len(l) for l in lineas)} pts de traza, {len(nuevos)} waypoints")


def autor_de(rel):
    partes = Path(rel).parts
    return partes[1] if len(partes) > 2 and partes[0] == "trazas" else ""


def main():
    puntos, trazas = [], []
    # limpiar multimedia anterior (se vuelve a copiar todo)
    if MEDIA.exists():
        for hijo in MEDIA.iterdir():
            if hijo.is_dir():
                shutil.rmtree(hijo)
    MEDIA.mkdir(parents=True, exist_ok=True)

    candidatos = []
    for p in sorted(RAIZ.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(RAIZ)
        if rel.parts[0] in IGNORAR:
            continue
        if p.suffix.lower() in (".gpx", ".zip"):
            candidatos.append(p)

    print(f"Archivos a procesar: {len(candidatos)}")
    with tempfile.TemporaryDirectory() as tmp:
        for p in candidatos:
            rel = p.relative_to(RAIZ).as_posix()
            if p.suffix.lower() == ".gpx":
                procesar_gpx(p, rel, indexar_archivos(p.parent), autor_de(rel), puntos, trazas)
            else:
                try:
                    destino = Path(tmp) / id_corto(rel)
                    with zipfile.ZipFile(p) as z:
                        z.extractall(destino)
                except zipfile.BadZipFile:
                    print(f"  ! zip inválido, se omite: {rel}")
                    continue
                indice = indexar_archivos(destino)
                for g in sorted(destino.rglob("*.gpx")):
                    sub = f"{rel}::{g.relative_to(destino).as_posix()}"
                    procesar_gpx(g, sub, indice, autor_de(rel), puntos, trazas)

    DATOS.mkdir(parents=True, exist_ok=True)

    def guardar(nombre, datos):
        (DATOS / nombre).write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")

    guardar("puntos.geojson", {"type": "FeatureCollection", "features": puntos})
    guardar("trazas.geojson", {"type": "FeatureCollection", "features": trazas})
    guardar("resumen.json", {
        "generado": iso(datetime.now(timezone.utc)),
        "trazas": len(trazas),
        "puntos": len(puntos),
        "fotos": sum(len(p["properties"]["fotos"]) for p in puntos),
        "audios": sum(len(p["properties"]["audios"]) for p in puntos),
    })
    print(f"Listo: {len(trazas)} trazas, {len(puntos)} puntos.")


if __name__ == "__main__":
    main()
