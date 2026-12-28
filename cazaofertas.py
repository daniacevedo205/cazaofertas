#!/usr/bin/env python3
"""CazaOfertas: vigila promos de viaje y avisa solo lo irrechazable.

Avisa con un issue de GitHub (cuando corre en Actions) o por Telegram.

Sin dependencias: Python 3.9+.

  python cazaofertas.py                 una pasada
  python cazaofertas.py --loop 30       corre siempre, cada 30 minutos
  python cazaofertas.py --dry-run       muestra todo y por qué, sin avisar ni guardar
  python cazaofertas.py --test-aviso    manda un aviso de prueba
"""
import argparse
import html
import json
import os
import re
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
DIA = 86400


# ---------- utilidades ----------

def normalizar(texto):
    """minúsculas, sin acentos ni emojis, espacios simples."""
    t = unicodedata.normalize("NFD", texto.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s$.,%/+-]", " ", t)).strip()


def bajar(url, headers=None, datos=None):
    req = urllib.request.Request(url, data=datos, headers={
        "User-Agent": "CazaOfertas/1.0 (uso personal)", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def contiene(texto, palabra):
    return re.search(r"\b" + re.escape(normalizar(palabra)) + r"\b", texto) is not None


# ---------- interpretar una promo escrita ----------

PRECIO = re.compile(r"(?:u\$[ds]|us\$|usd|(?<![\w$])\$)\s*(\d{1,3}(?:[.,]\d{3})+|\d+)")
DESCUENTO_DESPUES = re.compile(r"^\s*(?:off|de descuento|de regalo|menos)\b")
DESCUENTO_ANTES = re.compile(r"(?:descuentos? (?:de )?(?:hasta )?|ahorra (?:hasta )?|cupon (?:de )?)$")


CUOTAS_ANTES = re.compile(r"(?:(\d{1,2}) )?(?:cuotas?|pagos)(?: (?:sin interes|fijas|iguales))* (?:de|desde) $")


def extraer_precio(texto):
    """Precio en USD por persona, o None. Saltea descuentos ('U$D 300 OFF')."""
    t = normalizar(texto)
    for m in PRECIO.finditer(t):
        if DESCUENTO_DESPUES.search(t[m.end():]) or DESCUENTO_ANTES.search(t[:m.start()]):
            continue
        valor = int(re.sub(r"[.,]", "", m.group(1)))
        # "3 cuotas de U$D 298" son 894; sin cantidad de cuotas no se sabe el total.
        cuota = CUOTAS_ANTES.search(t[:m.start()])
        if cuota:
            if not cuota.group(1):
                continue
            valor *= int(cuota.group(1))
        if re.search(r"(?:para|por|x) (?:2|dos) personas|total (?:para|por) (?:2|dos)", t):
            valor /= 2
        return round(valor)
    return None


def buscar_zona(texto, cfg):
    t = normalizar(texto)
    for nombre, zona in cfg["zonas"].items():
        for lugar in zona["palabras"]:
            if contiene(t, lugar):
                return nombre, lugar
    return None, None


def interpretar_hotel(titulo, descripcion):
    """Precio por noche para dos, si es all inclusive y el mayor descuento anunciado."""
    t = normalizar(titulo + " " + descripcion)
    noche = None
    if re.search(r"\b(?:por|x|la) noche\b", t):
        noche = extraer_precio(titulo) or extraer_precio(descripcion)
        if noche and re.search(r"\bpor persona\b", t):
            noche *= 2
    pct = [int(x) for x in re.findall(r"(\d{2}) ?% ?(?:off|de descuento|dto|menos)", t)]
    return dict(precio=noche, descuento=max(pct, default=0),
                all_inclusive=bool(re.search(r"\ball inclusive\b|\btodo incluido\b", t)))


def interpretar(titulo, descripcion, cfg):
    t = normalizar(titulo)
    # El título manda; la descripción completa lo que falte.
    zona, lugar = buscar_zona(titulo, cfg)
    if not zona:
        zona, lugar = buscar_zona(descripcion, cfg)
    precio = extraer_precio(titulo) or extraer_precio(descripcion)

    if re.search(r"\bpaquetes?\b", t):
        tipo = "paquete"
    elif re.search(r"\b(vuelos?|pasajes?|aereos?|flights?|fares?)\b", t):
        tipo = "vuelo"
    elif re.search(r"\b(hotel|hoteles|alojamientos?|posadas?|all inclusive)\b", t):
        tipo = "hotel"
    else:
        tipo = "otro"

    completo = normalizar(titulo + " " + descripcion)
    if contiene(completo, "cordoba"):
        origen = "Córdoba"
    elif re.search(r"\b(bs\.? as|buenos aires|ezeiza|aeroparque)\b", completo):
        origen = "Buenos Aires"
    else:
        origen = "?"
    return dict(tipo=tipo, zona=zona, lugar=lugar, precio=precio, origen=origen)


# ---------- fuentes ----------

def fuente_rss(f, cfg):
    raiz = ET.fromstring(bajar(f["url"]))
    ofertas, descartados = [], 0
    for it in raiz.iter("item"):
        try:  # las promos viejas suelen estar vencidas
            if time.time() - parsedate_to_datetime(it.findtext("pubDate")).timestamp() > 3 * DIA:
                descartados += 1
                continue
        except (TypeError, ValueError):
            pass
        titulo = html.unescape(it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = html.unescape(re.sub(r"<[^>]+>", " ", it.findtext("description") or ""))
        desc = desc.split("La entrada ")[0]
        # Blogs internacionales: solo lo que SALE de los lugares pedidos.
        sale_de = f.get("sale_de")
        if sale_de and not re.search(r"\bfrom (?:(?!to )[\w,&]+ )*(?:" + "|".join(
                re.escape(normalizar(x)) for x in sale_de) + r")\b", normalizar(titulo)):
            descartados += 1
            continue
        if titulo and link:
            datos = interpretar(titulo, desc, cfg)
            # Algunos blogs marcan el tipo en el link: "...-rt-p.html" es vuelo.
            for marca, tipo in f.get("tipo_por_link", {}).items():
                if marca in link:
                    datos["tipo"] = tipo
            if datos["tipo"] == "hotel":
                datos.update(interpretar_hotel(titulo, desc))
            ofertas.append(dict(id=it.findtext("guid") or link, titulo=titulo, link=link,
                                fuente=f["nombre"], **datos))
    if not ofertas and not descartados:
        raise RuntimeError("el feed respondió pero vino vacío")
    return ofertas


AEROLINEAS = {"AR": "Aerolíneas Argentinas", "JA": "JetSMART", "WJ": "JetSMART", "FO": "Flybondi",
              "G3": "Gol", "LA": "LATAM", "JJ": "LATAM", "AD": "Azul", "AV": "Avianca", "CM": "Copa",
              "DM": "Arajet", "AA": "American", "UX": "Air Europa", "IB": "Iberia", "LL": "Level",
              "H2": "Sky", "BO": "Boliviana de Aviación", "OB": "Boliviana de Aviación"}


def detalle_vuelo(v):
    def tramo(nombre, escalas, minutos):
        if escalas is None:
            return ""
        como = "directo" if not escalas else f"{escalas} escala" + ("s" if escalas > 1 else "")
        return f"{nombre} {como}" + (f", {minutos // 60} h {minutos % 60:02d}" if minutos else "")
    partes = [AEROLINEAS.get(v.get("airline"), v.get("airline", "")),
              tramo("ida", v.get("transfers"), v.get("duration_to")),
              tramo("vuelta", v.get("return_transfers"), v.get("duration_back"))]
    return " · ".join(p for p in partes if p)


def fuente_travelpayouts(f, cfg):
    token = os.environ.get("TRAVELPAYOUTS_TOKEN")
    if not token:
        return []
    ofertas, errores, pedidos = [], [], 0
    for cod_origen, origen in f["origenes"].items():
        for destino, (zona, lugar) in f["destinos"].items():
            pedidos += 1
            q = urllib.parse.urlencode(dict(
                origin=cod_origen, destination=destino, currency="usd",
                one_way="false", sorting="price", limit=30))
            try:
                r = json.loads(bajar(
                    "https://api.travelpayouts.com/aviasales/v3/prices_for_dates?" + q,
                    {"X-Access-Token": token}))
            except Exception as e:  # una ruta caída no frena a las demás
                errores.append(f"{cod_origen}-{destino}: {e}")
                continue
            for v in r.get("data") or []:
                if not v.get("return_at"):
                    continue
                ida, vuelta = v["departure_at"][:10], v["return_at"][:10]
                noches = (datetime.fromisoformat(vuelta) - datetime.fromisoformat(ida)).days
                if not f["noches_min"] <= noches <= f["noches_max"]:
                    continue
                ofertas.append(dict(
                    id=f"tp:{cod_origen}:{destino}:{ida}:{vuelta}:{round(v['price'])}",
                    titulo=f"Vuelo {origen} - {lugar.title()}, "
                           f"{datetime.fromisoformat(ida):%d/%m/%Y} al "
                           f"{datetime.fromisoformat(vuelta):%d/%m/%Y} ({noches} noches)",
                    detalle=detalle_vuelo(v),
                    link="https://www.aviasales.com" + v.get("link", ""),
                    fuente=f["nombre"], tipo="vuelo", zona=zona, lugar=lugar,
                    precio=round(v["price"]), origen=origen))
                break  # solo el más barato de cada ruta
            time.sleep(0.3)
    if errores and len(errores) == pedidos:
        raise RuntimeError(errores[0])
    return ofertas


def fuente_cualquier_destino(f, cfg):
    """El vuelo más barato desde cada origen a cualquier lugar del mundo."""
    token = os.environ.get("TRAVELPAYOUTS_TOKEN")
    if not token:
        return []
    ciudades = {c["code"]: c for c in json.loads(
        bajar("https://api.travelpayouts.com/data/es/cities.json")) if c.get("code")}
    ofertas, ya = [], set()
    for cod_origen, origen in f["origenes"].items():
        q = urllib.parse.urlencode(dict(origin=cod_origen, currency="usd", one_way="false",
                                        unique="true", sorting="price", limit=1000))
        r = json.loads(bajar("https://api.travelpayouts.com/aviasales/v3/prices_for_dates?" + q,
                             {"X-Access-Token": token}))
        for v in sorted(r.get("data") or [], key=lambda v: v["price"]):
            destino = v.get("destination", "")
            ciudad = ciudades.get(destino, {})
            if not v.get("return_at") or (cod_origen, destino) in ya \
                    or destino in f["excluir"] or ciudad.get("country_code") in ("AR", None):
                continue
            ida, vuelta = v["departure_at"][:10], v["return_at"][:10]
            noches = (datetime.fromisoformat(vuelta) - datetime.fromisoformat(ida)).days
            if not f["noches_min"] <= noches <= f["noches_max"]:
                continue
            ya.add((cod_origen, destino))
            nombre = ciudad.get("name") or (ciudad.get("name_translations") or {}).get("en") or destino
            # La zona sale del país: hay ciudades con el mismo nombre (Barcelona, Córdoba).
            pais = ciudad["country_code"]
            zona = next((z for z, d in cfg["zonas"].items() if pais in d.get("paises", [])), None)
            if pais in ("BR", "US"):  # dentro de estos países el tope depende de la ciudad
                propia, _ = buscar_zona(nombre, cfg)
                zona = propia if propia in ("Nordeste de Brasil", "Miami y Florida") else zona
            ofertas.append(dict(
                id=f"tp:{cod_origen}:{destino}:{ida}:{vuelta}:{round(v['price'])}",
                titulo=f"Vuelo {origen} - {nombre} ({pais}), {datetime.fromisoformat(ida):%d/%m/%Y} al "
                       f"{datetime.fromisoformat(vuelta):%d/%m/%Y} ({noches} noches)",
                detalle=detalle_vuelo(v), link="https://www.aviasales.com" + v.get("link", ""),
                fuente=f["nombre"], tipo="vuelo", zona=zona, lugar=f"{normalizar(nombre)} ({pais.lower()})",
                precio=round(v["price"]), origen=origen))
        time.sleep(0.5)
    return ofertas


def fuente_paginas(f, cfg):
    """Precio "desde" publicado en el título o la descripción de páginas fijas."""
    ofertas, errores = [], []
    dia = f"{datetime.now(timezone.utc):%Y-%m-%d}"
    for p in f["paginas"]:
        try:
            cruda = bajar(p["url"]).decode("utf-8", "replace")
        except Exception as e:  # una página caída no frena a las demás
            errores.append(f"{p['titulo']}: {e}")
            continue
        finally:
            time.sleep(1)
        textos = re.findall(r"<title[^>]*>(.*?)</title>", cruda, re.S | re.I)[:1]
        for meta in re.findall(r"<meta\b[^>]*>", cruda, re.I):
            if re.search(r"""(?:name|property)=["'](?:og:)?(?:description|title)["']""", meta, re.I):
                textos += re.findall(r"""content=(["'])(.*?)\1""", meta, re.S)
        textos = [html.unescape(t[1] if isinstance(t, tuple) else t) for t in textos]
        precio = next((x for x in map(extraer_precio, textos) if x), None)
        if not precio or not any(contiene(normalizar(t), p["lugar"]) for t in textos):
            errores.append(f"{p['titulo']}: sin precio reconocible")
            continue
        ofertas.append(dict(id=f"pag:{p['url']}:{dia}:{precio}", titulo=p["titulo"],
                            link=p["url"], fuente=f["nombre"], tipo=p["tipo"], zona=p["zona"],
                            lugar=p["lugar"], precio=precio, origen=p.get("origen", "Córdoba"),
                            vigilada=True))
    for e in errores:
        print(f"  aviso {f['nombre']}: {e}", file=sys.stderr)
    if not ofertas:
        raise RuntimeError(errores[0] if errores else "sin páginas")
    return ofertas


def fuente_telegram(f, cfg):
    """Últimos mensajes de un canal público de Telegram (t.me/s/canal)."""
    cruda = bajar(f"https://t.me/s/{f['canal']}").decode("utf-8", "replace")
    ofertas = []
    for bloque in cruda.split('data-post="')[1:]:
        id_post = bloque.split('"', 1)[0]
        m = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', bloque, re.S)
        fecha = re.search(r'<time[^>]*datetime="([^"]+)"', bloque)
        if not m or not fecha:
            continue
        if time.time() - datetime.fromisoformat(fecha.group(1)).timestamp() > 3 * DIA:
            continue
        texto = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<br ?/?>", "\n", m.group(1))))
        titulo = " ".join(texto.split())[:160]
        datos = interpretar(titulo, texto, cfg)
        if datos["tipo"] == "hotel":
            datos.update(interpretar_hotel(titulo, texto))
        ofertas.append(dict(id=f"tg:{id_post}", titulo=titulo, link=f"https://t.me/{id_post}",
                            fuente=f["nombre"], **datos))
    if 'data-post="' not in cruda:
        raise RuntimeError("el canal no muestra mensajes")
    return ofertas


FUENTES = {"rss": fuente_rss, "telegram": fuente_telegram, "travelpayouts": fuente_travelpayouts,
           "cualquier_destino": fuente_cualquier_destino, "paginas": fuente_paginas}


# ---------- decidir si es irresistible ----------

def clave(o):
    return f"{o['tipo']}|{o['lugar'] or '?'}|{o['origen']}"


def evaluar(o, historial, cfg):
    """Devuelve (motivo o None, explicación)."""
    t = normalizar(o["titulo"])
    for p in cfg["palabras_error_tarifa"]:
        if contiene(t, p):
            return f"posible error de tarifa («{p}»)", ""
    if o["tipo"] == "hotel":
        tope = cfg["alojamiento"]["all_inclusive" if o.get("all_inclusive") else "posada"]
        if not o["zona"] or not (cfg.get("avisar_imperdibles") and telegram_listo()):
            return None, "hotel sin destino conocido o sin Telegram"
        if o["precio"] and o["precio"] <= tope:
            return f"imperdible: debajo de tu tope de USD {tope} la noche", ""
        if o.get("descuento", 0) >= cfg["alojamiento"]["descuento_minimo_pct"]:
            return f"imperdible: anuncia {o['descuento']}% de descuento", ""
        return None, f"hotel: supera USD {tope} la noche o el descuento es bajo ({o.get('descuento', 0)}%)"
    if o["precio"] is None:
        return None, "sin precio en USD"
    if o["tipo"] not in ("vuelo", "paquete"):
        return None, f"tipo «{o['tipo']}»: no se compara por precio"

    if o["zona"]:
        tope = cfg["zonas"][o["zona"]][o["tipo"]]
        if o["origen"] == "Córdoba":
            tope = round(tope * (1 + cfg["tolerancia_cordoba_pct"] / 100))
        limite = round(tope * cfg["factor_irrechazable"])
        if o["precio"] <= limite:
            return f"irrechazable: menos de USD {limite} para {o['zona']}", ""
        if cfg.get("avisar_imperdibles") and telegram_listo() and o["precio"] <= tope:
            return f"imperdible: debajo de tu tope de USD {tope} para {o['zona']}", ""
        explicacion = f"no llega a irrechazable (USD {limite})"
    else:
        explicacion = "destino sin tope definido"

    previos = [p for _, p in historial.get(clave(o), [])]
    if o["lugar"] and len(previos) >= cfg["historial_minimo"]:
        mediana = statistics.median(previos)
        baja = round((1 - o["precio"] / mediana) * 100)
        if baja >= cfg["baja_minima_pct"]:
            return f"{baja}% menos que lo habitual (USD {round(mediana)})", ""
        explicacion += f", {baja}% vs. lo habitual"
    return None, explicacion


def repetida(o, avisadas, cfg, ahora):
    """La misma ruta ya avisada hace poco solo vuelve si bajó de precio."""
    previa = avisadas.get(clave(o))
    if not previa or o["precio"] is None or previa[1] is None:
        return False
    dias = 30 if o.get("vigilada") else cfg["dias_sin_repetir"]
    reciente = ahora - previa[0] < dias * DIA
    return reciente and o["precio"] > previa[1] * 0.95


# ---------- avisar ----------

def telegram_listo():
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def mostrar_chat_id():
    """El bot le responde a cada chat con su número. No va al registro, que puede ser público."""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        r = json.loads(bajar(f"https://api.telegram.org/bot{token}/getUpdates"))
        chats = {m["message"]["chat"]["id"] for m in r.get("result", [])
                 if m.get("message", {}).get("chat", {}).get("type") == "private"}
        for i in chats:
            datos = urllib.parse.urlencode(dict(
                chat_id=i, text=f"Tu TELEGRAM_CHAT_ID es {i}. Cargalo como secret en GitHub.")).encode()
            bajar(f"https://api.telegram.org/bot{token}/sendMessage", datos=datos)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Telegram {e.code}: revisá TELEGRAM_BOT_TOKEN") from None
    print("Listo: mirá Telegram, el bot te mandó tu número." if chats
          else "Mandale un mensaje a tu bot en Telegram y volvé a correr esto.")


def telegram(texto, silencioso=False):
    token, chat = os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"]
    datos = urllib.parse.urlencode(dict(chat_id=chat, text=texto, parse_mode="HTML",
                                        disable_notification=str(silencioso).lower(),
                                        disable_web_page_preview="true")).encode()
    try:
        bajar(f"https://api.telegram.org/bot{token}/sendMessage", datos=datos)
    except urllib.error.HTTPError as e:
        # No mostrar la URL: lleva el token.
        raise RuntimeError(f"Telegram {e.code}: {e.read().decode(errors='replace')}") from None


def issue_github(titulo, texto):
    """GitHub le avisa al dueño del repo por mail y en la app de GitHub."""
    repo = os.environ["GITHUB_REPOSITORY"]
    datos = json.dumps(dict(title=titulo[:200], body=texto,
                            assignees=[repo.split("/")[0]])).encode()
    try:
        bajar(f"https://api.github.com/repos/{repo}/issues", {
            "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
            "Accept": "application/vnd.github+json"}, datos)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"GitHub {e.code}: {e.read().decode(errors='replace')}") from None


def avisar(titulo, texto, silencioso=False):
    if telegram_listo():
        telegram(texto, silencioso)
    elif os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY"):
        issue_github(titulo, texto)
    else:
        print("[sin avisos configurados]\n" + texto + "\n")


def mensaje(o, motivo):
    precio = "ver nota" if o["precio"] is None else \
        f"USD {o['precio']} por persona (USD {o['precio'] * 2} los dos)"
    if o["tipo"] == "hotel" and o["precio"]:
        precio = f"USD {o['precio']} por noche los dos"
    emoji = "⭐ IMPERDIBLE" if motivo.startswith("imperdible") else "🚨 IRRECHAZABLE"
    return (f"{emoji}\n<b>{html.escape(o['titulo'])}</b>\n\n"
            f"💵 {precio}\n" + ("" if o["tipo"] == "hotel" else f"🛫 Sale de: {o['origen']}\n")
            + (f"✈️ {html.escape(o['detalle'])}\n" if o.get("detalle") else "") +
            f"✅ {html.escape(motivo)}\n📰 {html.escape(o['fuente'])}\n\n"
            f"{html.escape(o['link'])}")


def resumen_semanal(e, ahora):
    """Los lunes desde las 9 (Argentina), en silencio. La primera vez, enseguida."""
    ar = datetime.fromtimestamp(ahora - 3 * 3600, timezone.utc)
    primera = not e["resumen"]
    if not telegram_listo() or not e["ultimos"] or not (
            primera or (ar.weekday() == 0 and ar.hour >= 9 and ahora - e["resumen"] > 2 * DIA)):
        return
    lineas = ["📋 <b>Lo más barato de estos días</b>", "Precio por persona, a confirmar en cada página."]
    for tipo, titulo in (("vuelo", "✈️ Vuelos"), ("paquete", "🧳 Paquetes")):
        for origen in ("Córdoba", "Buenos Aires"):
            filas = sorted((v["precio"], k.split("|")[1], v["link"]) for k, v in e["ultimos"].items()
                           if k.split("|")[0] == tipo and k.split("|")[2] == origen)[:6]
            if filas:
                lineas.append(f"\n<b>{titulo} desde {origen}</b>")
                lineas += [f'USD {p} · <a href="{html.escape(u)}">{html.escape(l.title())}</a>'
                           for p, l, u in filas]
    filas = sorted((v["precio"], k.split("|")[1], v["link"]) for k, v in e["ultimos"].items()
                   if k.startswith("hotel|"))[:6]
    if filas:
        lineas.append("\n<b>🏨 Alojamientos, por noche los dos</b>")
        lineas += [f'USD {p} · <a href="{html.escape(u)}">{html.escape(l.title())}</a>'
                   for p, l, u in filas]
    telegram("\n".join(lineas), silencioso=True)
    e["resumen"] = ahora


# ---------- una pasada ----------

def cargar_estado(ruta):
    vacio = dict(vistas={}, historial={}, avisadas={}, fallas={}, revisadas={}, ultimos={}, resumen=0, avisos=[])
    return {**vacio, **json.loads(ruta.read_text("utf-8"))} if ruta.exists() else vacio


def guardar_estado(ruta, e, ahora):
    e["vistas"] = {k: v for k, v in e["vistas"].items() if ahora - v < 90 * DIA}
    e["historial"] = {k: [x for x in v if ahora - x[0] < 180 * DIA][-200:]
                      for k, v in e["historial"].items()}
    e["ultimos"] = {k: v for k, v in e["ultimos"].items() if ahora - v["t"] < 8 * DIA}
    e["avisos"] = [a for a in e["avisos"] if ahora - a["t"] < 3 * DIA][-60:]
    tmp = ruta.with_suffix(".tmp")
    tmp.write_text(json.dumps(e, ensure_ascii=False, indent=1, sort_keys=True), "utf-8")
    tmp.replace(ruta)


def pasada(cfg, ruta_estado, dry_run=False):
    e, ahora = cargar_estado(ruta_estado), int(time.time())
    nuevas = avisos = 0
    for f in cfg["fuentes"]:
        if not f.get("activa", True):
            continue
        espera = f.get("cada_horas", 0) * 3600 - 600
        if not dry_run and ahora - e["revisadas"].get(f["nombre"], 0) < espera:
            continue
        try:
            ofertas = FUENTES[f["tipo"]](f, cfg)
            e["fallas"][f["nombre"]] = 0
            if ofertas:
                e["revisadas"][f["nombre"]] = ahora
        except Exception as ex:
            n = e["fallas"].get(f["nombre"], 0) + 1
            e["fallas"][f["nombre"]] = n
            print(f"FALLA {f['nombre']} ({n} seguidas): {ex}", file=sys.stderr)
            if n == cfg["avisar_falla_tras"] and not dry_run:
                avisar(f"Falla la fuente {f['nombre']}", f"⚠️ La fuente «{html.escape(f['nombre'])}» falló {n} veces seguidas. "
                         "Puede que me esté perdiendo ofertas.")
            continue

        for o in ofertas:
            if o["id"] in e["vistas"] and not dry_run:
                continue
            nuevas += 1
            motivo, explicacion = evaluar(o, e["historial"], cfg)
            # La primera vez que se mira una página se toma como punto de partida:
            # después avisa cuando baja, no por el precio que ya tenía.
            if motivo and o.get("vigilada") and clave(o) not in e["avisadas"] \
                    and not motivo.startswith("irrechazable"):
                motivo, explicacion = None, f"punto de partida ({motivo})"
                if not dry_run:
                    e["avisadas"][clave(o)] = [ahora, o["precio"]]
            if motivo and repetida(o, e["avisadas"], cfg, ahora):
                motivo, explicacion = None, "ya avisada hace poco a precio similar"
            if dry_run:
                print(f"{'🔥 AVISA ' if motivo else '   pasa  '} USD {o['precio'] or '-':>5} "
                      f"{o['tipo']:<8}{o['origen']:<13}{(o['lugar'] or '?'):<20} "
                      f"{motivo or explicacion}\n           {o['titulo'][:100]} {o.get('detalle', '')}")
                avisos += bool(motivo)
                continue
            if motivo:
                # Si el aviso falla, cortamos acá: no queda como vista y se reintenta.
                try:
                    precio = f"USD {o['precio']} · " if o["precio"] else ""
                    avisar(f"🔥 {precio}{o['titulo']}", mensaje(o, motivo), motivo.startswith("imperdible"))
                except Exception:
                    guardar_estado(ruta_estado, e, ahora)
                    raise
                e["avisadas"][clave(o)] = [ahora, o["precio"]]
                avisos += 1
                # Lo que se avisó en los últimos días: Claude lo revisa y lo pasa a la página.
                e["avisos"].append(dict(t=ahora, motivo=motivo, detalle=o.get("detalle", ""),
                                        **{k: o[k] for k in ("titulo", "tipo", "origen", "lugar",
                                                             "precio", "link", "fuente")}))
            e["vistas"][o["id"]] = ahora
            if o["precio"] and o["lugar"] and o["tipo"] in ("vuelo", "paquete", "hotel"):
                e["historial"].setdefault(clave(o), []).append([ahora, o["precio"]])
                previo = e["ultimos"].get(clave(o))
                if not previo or o.get("vigilada") or o["precio"] <= previo["precio"]:
                    e["ultimos"][clave(o)] = dict(t=ahora, precio=o["precio"], link=o["link"])
    if not dry_run:
        try:
            resumen_semanal(e, ahora)
        finally:
            guardar_estado(ruta_estado, e, ahora)
    print(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC: {nuevas} nuevas, {avisos} avisos")


def cargar_env():
    ruta = BASE / ".env"
    if ruta.exists():
        for linea in ruta.read_text("utf-8").splitlines():
            if "=" in linea and not linea.lstrip().startswith("#"):
                k, v = linea.split("=", 1)
                if v.strip():
                    os.environ.setdefault(k.strip(), v.strip())


def main():
    p = argparse.ArgumentParser(description="Caza ofertas de viaje")
    p.add_argument("--loop", type=int, metavar="MIN", help="repetir cada MIN minutos")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--test-aviso", action="store_true")
    p.add_argument("--config", type=Path, default=BASE / "config.json")
    p.add_argument("--estado", type=Path, default=BASE / "estado.json")
    a = p.parse_args()
    cargar_env()
    if os.environ.get("TELEGRAM_BOT_TOKEN") and not os.environ.get("TELEGRAM_CHAT_ID"):
        mostrar_chat_id()
        if a.test_aviso:
            return
    if a.test_aviso:
        avisar("✅ CazaOfertas conectado", "✅ CazaOfertas conectado. Te escribo solo cuando aparezca algo muy bueno.")
        return
    while True:
        # Se relee en cada vuelta: podés tocar los topes sin reiniciar.
        try:
            pasada(json.loads(a.config.read_text("utf-8")), a.estado, a.dry_run)
        except Exception as ex:
            if not a.loop:
                raise
            print(f"ERROR en la pasada: {ex}", file=sys.stderr)
        if not a.loop:
            return
        time.sleep(max(a.loop, 10) * 60)


if __name__ == "__main__":
    main()
