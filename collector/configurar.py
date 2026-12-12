"""Cambia UN ajuste de la Nimbus (Ariston NET). Se lanza a mano desde el workflow
«Nimbus: cambiar ajuste».

Variables de entorno (las rellena el workflow):
  ACCION   qué cambiar (ver ACCIONES más abajo) o «comprobar» (solo lee)
  ZONA     «día», «noche» o «ambas» (solo para las acciones por zona)
  VALOR    valor nuevo (número con punto o coma, o el texto que pida la acción)
  APLICAR  «true» para escribir de verdad; con cualquier otra cosa solo valida y dice
           qué haría, sin tocar la Nimbus ni la hoja.
  Más ARISTON_USER, ARISTON_PASSWORD, ARISTON_GATEWAY (opcional) y las de sheets.py.

Seguridad:
  - Una sola escritura por ejecución, a un único dato (o el mismo dato en las dos zonas).
  - El valor se valida dos veces: contra los límites de este fichero y contra el rango
    (mínimo, máximo, paso) u opciones que la propia unidad declara. Si no cuadra, no se
    escribe nada.
  - Con APLICAR=true se guarda en «Ajustes Nimbus» una foto antes y otra después, y se
    comprueba leyendo otra vez que la unidad ha aceptado el valor.
  - Fuera de alcance, a propósito: resistencia de apoyo, parámetros de instalador,
    curva/pendiente climática y cualquier dato que no esté en ACCIONES.
  - El log no muestra el id de la instalación ni los valores actuales (el repo es
    público): solo rangos, opciones y si el cambio se ha hecho.
"""
import datetime as dt
import os
import sys
import time

import ariston
import sheets

ZONAS = {"día": [1], "dia": [1], "noche": [2], "ambas": [1, 2]}

# Modos de la instalación permitidos (PlantMode). Apagado, vacaciones y refrigeración
# quedan fuera.
MODOS = {"calefaccion+acs": 1, "solo-calefaccion": 2, "solo-acs": 0}

# acción → (item de Ariston NET, ¿por zona?, tipo, límites propios (mín, máx) o None)
ACCIONES = {
    "consigna-confort-zona": ("ZoneComfortTemp", True, "num", (18, 23)),
    "consigna-reducida-zona": ("ZoneEconomyTemp", True, "num", (18, 23)),
    "modo-instalacion": ("PlantMode", False, "modo", None),
    "acs-modo": ("DhwMode", False, "opcion", None),
    "acs-confort": ("DhwTimeProgComfortTemp", False, "num", (40, 60)),
    "acs-reducida": ("DhwTimeProgEconomyTemp", False, "num", (30, 50)),
    "termorregulacion-auto": ("AutomaticThermoregulation", False, "sino", None),
    # La unidad admite 20–60 °C; para radiadores de baja temperatura se limita a 35–55.
    "ida-zona": ("HeatingFlowTemp", True, "num", (35, 55)),
}

# Lo que lee «comprobar»: todo lo anterior más la antilegionela (solo lectura: la API
# no tiene una orden de «lanzar ahora»).
COMPROBAR_PLANTA = ["PlantMode", "DhwMode", "DhwTimeProgComfortTemp", "DhwTimeProgEconomyTemp",
                    "AutomaticThermoregulation", "AntilegionellaOnOff", "AntilegionellaTemp",
                    "AntilegionellaFreq"]
COMPROBAR_ZONA = ["ZoneComfortTemp", "ZoneEconomyTemp", "HeatingFlowTemp"]


class Rechazado(Exception):
    """Valor no válido: no se escribe nada."""


def raw_items(ar, plant_items, zone_items, zones=(1, 2)):
    """Items tal cual los da Ariston (valor, min, max, step, options, optTexts),
    por clave «Item» o «Item_zona»."""
    body = {
        "useCache": False,
        "items": [{"id": i, "zn": 0} for i in plant_items]
                 + [{"id": i, "zn": z} for z in zones for i in zone_items],
        "features": ar.features,
    }
    data = ar.request("POST", f"remote/dataItems/{ar.gw}/get?umsys=si", "lectura de datos",
                      json=body)
    return {it["id"] + (f"_{it['zone']}" if it.get("zone") else ""): it for it in data["items"]}


def numero(txt):
    try:
        return float(str(txt).strip().replace(",", "."))
    except ValueError:
        raise Rechazado(f"«{txt}» no es un número")


def rango_txt(it):
    return f"{ariston.num(it.get('min'))}–{ariston.num(it.get('max'))} (paso {ariston.num(it.get('step'))})"


def validar(accion, it, valor, items, zona):
    """Devuelve el valor que se escribirá, o lanza Rechazado."""
    item, _, tipo, limites = ACCIONES[accion]
    if it is None or it.get("value") is None:
        raise Rechazado(f"la unidad no ofrece «{item}»")
    if tipo == "num":
        x = numero(valor)
        lo, hi = limites
        if not lo <= x <= hi:
            raise Rechazado(f"{x:g} está fuera de los límites de este script ({lo}–{hi})")
        umin, umax, step = it.get("min"), it.get("max"), it.get("step")
        if umin is not None and x < umin or umax is not None and x > umax:
            raise Rechazado(f"{x:g} está fuera del rango de la unidad ({rango_txt(it)})")
        if step:
            base = umin or 0
            if abs(round((x - base) / step) * step + base - x) > 1e-6:
                raise Rechazado(f"{x:g} no encaja con el paso de la unidad ({rango_txt(it)})")
        # Reducida nunca por encima de confort (y al revés).
        pares = {"ZoneEconomyTemp": ("ZoneComfortTemp", "le"), "ZoneComfortTemp": ("ZoneEconomyTemp", "ge"),
                 "DhwTimeProgEconomyTemp": ("DhwTimeProgComfortTemp", "le"),
                 "DhwTimeProgComfortTemp": ("DhwTimeProgEconomyTemp", "ge")}
        if item in pares:
            otro, rel = pares[item]
            otro_it = items.get(otro + (f"_{zona}" if zona else ""))
            if otro_it and otro_it.get("value") is not None:
                if rel == "le" and x > otro_it["value"]:
                    raise Rechazado("la reducida no puede quedar por encima de la de confort")
                if rel == "ge" and x < otro_it["value"]:
                    raise Rechazado("la de confort no puede quedar por debajo de la reducida")
        return x
    if tipo == "sino":
        v = str(valor).strip().lower()
        if v in ("sí", "si", "1", "on", "true"):
            return 1.0
        if v in ("no", "0", "off", "false"):
            return 0.0
        raise Rechazado("usa «sí» o «no»")
    if tipo == "modo":
        clave = str(valor).strip().lower().replace(" ", "")
        if clave not in MODOS:
            raise Rechazado(f"modo no permitido; usa uno de: {', '.join(MODOS)}")
        x = MODOS[clave]
        if it.get("options") and x not in it["options"]:
            raise Rechazado("la unidad no ofrece ese modo")
        return x
    if tipo == "opcion":
        opts, texts = it.get("options") or [], it.get("optTexts") or []
        v = str(valor).strip().lower()
        for o, t in zip(opts, texts):
            if v == str(t).strip().lower():
                return o
        raise Rechazado(f"opción desconocida; la unidad ofrece: {', '.join(map(str, texts))}")
    raise Rechazado("tipo de acción desconocido")


def leer_todo(ar):
    """La misma lectura que hace el recolector, para la foto de «Ajustes Nimbus»."""
    return ar.items(ariston.SAMPLE_ITEMS + ariston.SETTINGS_ITEMS,
                    ariston.ZONE_SAMPLE_ITEMS + ariston.ZONE_SETTINGS_ITEMS)


def foto(ar, sh, que):
    now = dt.datetime.now(ariston.TZ).replace(microsecond=0, tzinfo=None)
    ariston.ajustes(ar, sh, now, leer_todo(ar), force=True)
    print(f"Foto de {que} guardada en «Ajustes Nimbus»", flush=True)


def comprobar(ar):
    items = raw_items(ar, COMPROBAR_PLANTA, COMPROBAR_ZONA)
    print("Qué ofrece la unidad (sin valores actuales: están en «Ajustes Nimbus»):")
    for key in COMPROBAR_PLANTA + [f"{i}_{z}" for z in (1, 2) for i in COMPROBAR_ZONA]:
        it = items.get(key)
        if not it or it.get("value") is None:
            print(f"  {key}: no disponible")
        elif it.get("optTexts"):
            print(f"  {key}: opciones {', '.join(map(str, it['optTexts']))}")
        elif it.get("min") is not None or it.get("max") is not None:
            print(f"  {key}: {rango_txt(it)}")
        else:
            print(f"  {key}: disponible")
    return 0


def main():
    accion = os.environ.get("ACCION", "comprobar").strip()
    aplicar = os.environ.get("APLICAR", "").strip().lower() == "true"
    try:
        ar = ariston.Ariston(os.environ["ARISTON_USER"], os.environ["ARISTON_PASSWORD"])
    except Exception as e:
        print("Error al conectar:", ariston.describe(e), file=sys.stderr, flush=True)
        return 1
    if accion == "comprobar":
        return comprobar(ar)
    if accion not in ACCIONES:
        print(f"Acción desconocida: {accion}", file=sys.stderr)
        return 1
    item, por_zona, _, _ = ACCIONES[accion]
    zonas = [0]
    if por_zona:
        zonas = ZONAS.get(os.environ.get("ZONA", "").strip().lower())
        if not zonas:
            print("Indica la zona: día, noche o ambas", file=sys.stderr)
            return 1
    valor = os.environ.get("VALOR", "")

    # 1. Validar todo antes de escribir nada.
    plant = [] if por_zona else [item]
    zone = [item] if por_zona else []
    for i, otro in (("ZoneComfortTemp", "ZoneEconomyTemp"), ("DhwTimeProgComfortTemp", "DhwTimeProgEconomyTemp")):
        for a, b in ((i, otro), (otro, i)):
            if item == a:
                (zone if por_zona else plant).append(b)
    try:
        items = raw_items(ar, plant, zone)
        cambios = []
        for z in zonas:
            it = items.get(item + (f"_{z}" if z else ""))
            nuevo = validar(accion, it, valor, items, z)
            if it.get("value") == nuevo:
                print(f"{accion} {ariston.ZONE_NAMES.get(z, '')}: ya tiene ese valor, no se cambia")
            else:
                cambios.append((z, it.get("value"), nuevo))
    except Rechazado as e:
        print(f"No se cambia nada: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print("Error al leer:", ariston.describe(e), file=sys.stderr, flush=True)
        return 1
    if not cambios:
        return 0
    donde = ", ".join(ariston.ZONE_NAMES.get(z, "planta") for z, _, _ in cambios)
    if not aplicar:
        print(f"Prueba: {accion} ({donde}) → valor válido. No se ha escrito nada "
              "(marca «aplicar» para hacerlo de verdad).")
        return 0

    # 2. Foto de antes, escritura, comprobación y foto de después.
    sh = sheets.open_sheet()
    foto(ar, sh, "antes")
    body = {"items": [{"id": item, "prevValue": prev, "value": new, "zone": z}
                      for z, prev, new in cambios],
            "features": ar.features}
    try:
        ar.request("POST", f"remote/dataItems/{ar.gw}/set?umsys=si", "escritura", json=body)
    except Exception as e:
        print("Ariston NET rechazó el cambio:", ariston.describe(e), file=sys.stderr, flush=True)
        foto(ar, sh, "después")
        return 1
    ok = False
    for espera in (10, 20, 30):
        time.sleep(espera)
        leido = raw_items(ar, [] if por_zona else [item], [item] if por_zona else [])
        ok = all(sheets.same(leido.get(item + (f"_{z}" if z else ""), {}).get("value"), new)
                 for z, _, new in cambios)
        if ok:
            break
    foto(ar, sh, "después")
    if ok:
        print(f"Hecho: {accion} ({donde}) aplicado y comprobado.")
        return 0
    print(f"Enviado, pero la unidad aún no muestra el valor nuevo ({accion}, {donde}). "
          "Revisa «Ajustes Nimbus» en la próxima lectura.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
