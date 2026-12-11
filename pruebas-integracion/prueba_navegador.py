"""Prueba en Chrome (Playwright) de las pantallas resueltas en la integración.

- Sirve public/ en http://127.0.0.1:8765 (dominio "local" → vecired.js elige staging).
- Simula las respuestas del backend de staging; cualquier llamada a producción se
  bloquea y hace fallar la prueba.
- Las hojas de estilo y scripts de CDN (Tailwind, fuentes, Leaflet) no se cargan
  (sin red): se prueba comportamiento, no apariencia.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

PUBLIC = Path("/home/claude/vecired2.0/public")
BASE = "http://127.0.0.1:8765"
STAGING = "https://vecired20-staging-int08.up.railway.app"
PRODUCCION = "vecired20-production"

resultados = []


def ok(cond, texto):
    resultados.append((bool(cond), texto))
    print(("OK   " if cond else "FALLO") + "  " + texto)


PERFIL_PRIVADO = {
    "nombre_legal": "Pro Prueba", "nombre_publico": "Pro", "especialidad": "Gasfitería",
    "descripcion": "", "tarifa_visita": None, "tarifa_urgencia": None, "radio_cobertura_km": 5,
    "etiquetas": ["Calefont"], "certificaciones": [], "privacidad": {}, "notificaciones": {},
    "estado_verificacion": "pendiente", "barrio": "Centro",
}
PERFIL_PUBLICO = {
    "id": 77, "nombre_corto": "Pro P.", "nombre_publico": "Pro", "especialidad": "Gasfitería",
    "verificado": False, "etiquetas": [], "trabajos": [], "certificaciones": [], "comunas": [],
    "barrio": "Centro", "descripcion": "", "radio_cobertura_km": 5,
}


def preparar(context, estado):
    def ruta(route):
        url = route.request.url
        if url.startswith(BASE):
            return route.continue_()
        if PRODUCCION in url:
            estado["produccion"].append(url)
            return route.abort()
        if url.startswith(STAGING):
            req = route.request
            estado["api"].append((req.method, url.replace(STAGING, ""), req.headers.get("authorization"),
                                  req.post_data))
            cuerpo = {}
            if url.endswith("/profesionales/me/perfil") and req.method == "GET":
                cuerpo = PERFIL_PRIVADO
            elif url.endswith("/profesionales/me/perfil") and req.method == "PUT":
                cuerpo = {**PERFIL_PRIVADO, **json.loads(req.post_data or "{}")}
            elif url.endswith("/profesionales/77/perfil-publico"):
                cuerpo = PERFIL_PUBLICO
            elif req.method == "OPTIONS":
                return route.fulfill(status=204)
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(cuerpo),
                                 headers={"Access-Control-Allow-Origin": "*"})
        return route.abort()   # CDN y demás: sin red
    context.route("**/*", ruta)


def abrir(browser, ruta, sesion=None, ancho=390):
    estado = {"produccion": [], "api": [], "errores": []}
    context = browser.new_context(viewport={"width": ancho, "height": 844})
    if sesion:
        context.add_init_script(
            "sessionStorage.setItem('vecired:user', %s);sessionStorage.setItem('vecired:token', %s);"
            "sessionStorage.setItem('vecired:role', %s);"
            % (json.dumps(json.dumps(sesion["user"])), json.dumps(json.dumps(sesion["token"])),
               json.dumps(json.dumps("tech"))))
    preparar(context, estado)
    page = context.new_page()
    # "tailwind is not defined": el CDN de Tailwind no se carga sin red; no es un error del código.
    page.on("pageerror", lambda e: None if "tailwind is not defined" in str(e) else estado["errores"].append(str(e)))
    page.goto(BASE + ruta, wait_until="load")
    page.wait_for_timeout(600)
    return context, page, estado


def chips(page):
    return page.eval_on_selector_all(
        "#tags-container > *", "els => els.map(e => (e.firstElementChild || e).textContent.trim())")


def main():
    servidor = subprocess.Popen([sys.executable, "-m", "http.server", "8765", "--bind", "127.0.0.1"],
                                cwd=PUBLIC, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
            sesion = {"user": {"id": "77", "nombre": "Pro Prueba", "rol": "tech", "perfil": "certificado"},
                      "token": "TOKEN77"}

            # ---------------- INT-08 ----------------
            ctx, page, est = abrir(browser, "/INT-08.html", sesion, ancho=320)
            page.wait_for_function("document.querySelector('#tags-container') && "
                                   "document.querySelector('#tags-container').textContent.includes('Calefont')",
                                   timeout=5000)
            ok(page.title() == "INT-08 Perfil del técnico | VeciRed", "INT-08: <title> de v0.app")
            ok(page.locator("#tag-add").count() == 0, "INT-08: no existe el botón duplicado #tag-add")
            ok(page.locator(".vr-action-bar").count() == 1, "INT-08: barra de acciones con clase vr-action-bar")
            ok("min-w-0" in (page.get_attribute("#tag-input", "class") or "")
               and "shrink-0" in (page.get_attribute("#tag-agregar", "class") or ""),
               "INT-08: clases anti-desbordamiento en campo y botón")
            ok(page.eval_on_selector("#tag-input", "e => e.labels.length === 1 && e.labels[0].textContent.trim() === 'Nueva especialidad'"),
               "INT-08: el campo tiene su etiqueta accesible «Nueva especialidad»")
            ok(any(m == "GET" and u == "/profesionales/me/perfil" and a == "Bearer TOKEN77"
                   for m, u, a, _ in est["api"]), "INT-08: carga el perfil desde staging con el token")
            ok(chips(page) == ["Calefont"], "INT-08: muestra la especialidad guardada")

            page.fill("#tag-input", "Termos")
            page.click("#tag-agregar")
            page.fill("#tag-input", "Duchas")
            page.press("#tag-input", "Enter")
            page.fill("#tag-input", "termos")
            page.click("#tag-agregar")
            ok(chips(page) == ["Calefont", "Termos", "Duchas"],
               "INT-08: agrega con botón y con Enter, sin duplicados ni chips repetidos (%s)" % chips(page))
            page.locator("#tags-container > *").first.locator("button").click()
            ok(chips(page) == ["Termos", "Duchas"], "INT-08: elimina una especialidad (%s)" % chips(page))

            page.locator('[data-int08-accion="guardar"]').first.click()
            page.wait_for_timeout(600)
            puts = [(a, b) for m, u, a, b in est["api"] if m == "PUT"]
            ok(len(puts) == 1, "INT-08: guardar envía exactamente 1 PUT")
            if puts:
                ok(puts[0][0] == "Bearer TOKEN77", "INT-08: el PUT lleva el token")
                ok(json.loads(puts[0][1]).get("etiquetas") == ["Termos", "Duchas"],
                   "INT-08: el PUT guarda las especialidades agregadas y quita la eliminada")
            ok(not est["produccion"], "INT-08: ninguna llamada a producción")
            ok(not est["errores"], "INT-08: sin errores de JavaScript %s" % est["errores"][:2])
            ctx.close()

            # ---------------- INT-13 perfil real ----------------
            ctx, page, est = abrir(browser, "/INT-13.html?profile=77")
            page.wait_for_function("document.title.indexOf('Pro P.') === 0", timeout=5000)
            page.wait_for_timeout(300)
            avisos = lambda: page.eval_on_selector_all(
                "p[role=status]", "els => els.filter(e => !e.hidden && /Aún no hay opiniones/.test(e.textContent)).length")
            ok(avisos() == 0, "INT-13 real: sin el aviso extra de v0.app al cargar")
            pestanas = page.locator("[data-review-tabs] > button")
            for i in range(pestanas.count()):
                pestanas.nth(i).click()
            ok(avisos() == 0, "INT-13 real: sin avisos duplicados al pulsar las %d pestañas" % pestanas.count())
            ok(pestanas.count() > 0 and pestanas.first.text_content().strip() == "Todas (0)",
               "INT-13 real: la pestaña dice «Todas (0)» (int-13.js)")
            ok(page.locator("button:has-text('opiniones restantes'), button:has-text('opiniones más')").count() == 0,
               "INT-13 real: sin botón «Ver más» de ejemplo")
            boton = page.locator('button[aria-label="Más información sobre el sello"]')
            ok(boton.count() == 1, "INT-13 real: tooltip del sello presente")
            if boton.count():
                boton.click()
                ok(page.locator("#vr-seal-tip").is_visible(), "INT-13 real: el tooltip se abre")
                page.keyboard.press("Escape")
                ok(not page.locator("#vr-seal-tip").is_visible(), "INT-13 real: Escape cierra el tooltip")
            ok(any(u == "/profesionales/77/perfil-publico" for _, u, _, _ in est["api"]),
               "INT-13 real: pide el perfil a staging")
            ok(not est["produccion"], "INT-13 real: ninguna llamada a producción")
            ok(not est["errores"], "INT-13 real: sin errores de JavaScript %s" % est["errores"][:2])
            ctx.close()

            # ---------------- INT-13 perfil de demostración ----------------
            ctx, page, est = abrir(browser, "/INT-13.html")
            visibles = lambda: page.eval_on_selector_all(
                ".space-y-space-lg.mt-space-md > article", "els => els.filter(e => !e.hidden && e.offsetParent !== null).length")
            pestanas = page.locator("[data-review-tabs] > button")
            total = visibles()
            ok(pestanas.count() == 3 and total > 0, "INT-13 demo: pestañas y opiniones de ejemplo (%d visibles)" % total)
            if pestanas.count() == 3:
                todas = page.eval_on_selector_all(".space-y-space-lg.mt-space-md > article", "els => els.length")
                pestanas.nth(2).click()
                cinco = visibles()
                ok(pestanas.nth(2).get_attribute("aria-pressed") == "true" and cinco <= todas,
                   "INT-13 demo: filtro «5 estrellas» activo (%d de %d opiniones)" % (cinco, todas))
                pestanas.nth(0).click()
                ok(visibles() == min(3, todas), "INT-13 demo: «Todas» vuelve a mostrar las 3 primeras (%d)" % visibles())
            ok(not est["errores"], "INT-13 demo: sin errores de JavaScript %s" % est["errores"][:2])
            ctx.close()

            # ---------------- INT-14 destino desde la URL ----------------
            ctx, page, est = abrir(browser, "/INT-14.html?profile=seed-t-lucia")
            ok(page.locator('input[name="vr-request-destination"][value="specific"]').is_checked(),
               "INT-14: ?profile= marca «solicitud dirigida»")
            ok("Lucía Muñoz" in (page.text_content("#vr-request-destination-status") or ""),
               "INT-14: el estado nombra a la profesional de la URL")
            ok(page.eval_on_selector("#vr-specific-professional-wrap", "e => !e.classList.contains('hidden')"),
               "INT-14: el selector de profesional está visible")
            ok(not est["errores"], "INT-14 dirigida: sin errores de JavaScript %s" % est["errores"][:2])
            ctx.close()
            ctx, page, est = abrir(browser, "/INT-14.html?destino=general")
            ok(page.locator('input[name="vr-request-destination"][value="general"]').is_checked(),
               "INT-14: ?destino=general marca «solicitud general»")
            ok(not est["errores"], "INT-14 general: sin errores de JavaScript %s" % est["errores"][:2])
            ctx.close()

            # ---------------- INT-15 carga ----------------
            ctx, page, est = abrir(browser, "/INT-15.html")
            ok(not est["errores"], "INT-15: carga sin errores de JavaScript %s" % est["errores"][:2])
            ok(not est["produccion"], "INT-15: ninguna llamada a producción")
            ctx.close()
            browser.close()
    finally:
        servidor.terminate()

    fallos = [t for c, t in resultados if not c]
    print("\n%d comprobaciones, %d fallos" % (len(resultados), len(fallos)))
    sys.exit(1 if fallos else 0)


if __name__ == "__main__":
    main()
