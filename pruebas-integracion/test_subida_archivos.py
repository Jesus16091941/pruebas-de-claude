"""Pruebas de la lógica de subida de archivos y registro (Etapa 1 · Seguridad).

Ejecuta las funciones reales de backend/main.py con:
- sustitutos mínimos de fastapi y sqlalchemy (carpeta stubs/), y
- una base de datos en memoria que imita las consultas que usa main.py.

No prueba el análisis HTTP de FastAPI ni MariaDB real: eso queda para staging.
"""
import asyncio
import hashlib
import importlib.util
import shutil
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import pytest

AQUI = Path(__file__).resolve().parent
REPO = Path("/home/claude/vecired2.0")
sys.path.insert(0, str(AQUI / "stubs"))

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PDF = b"%PDF-1.7\n" + b"\x00" * 64


# ---------------------------------------------------------------------------
# Base de datos en memoria
# ---------------------------------------------------------------------------

class Resultado:
    def __init__(self, filas=None, lastrowid=None, escalar=None):
        self._filas = filas or []
        self.lastrowid = lastrowid
        self._escalar = escalar

    def mappings(self):
        return self

    def first(self):
        return self._filas[0] if self._filas else None

    def all(self):
        return list(self._filas)

    def __iter__(self):
        return iter(self._filas)

    def scalar(self):
        return self._escalar

    def scalar_one(self):
        return self._escalar


class BD:
    def __init__(self):
        self.estado = {
            "usuarios": {},      # id_usuario -> {rol, estado, correo}
            "perfiles": {},      # id_usuario -> id_perfil
            "sesiones": {},      # token_hash -> {id_usuario, revocada, expirada}
            "archivos": [],      # {id_perfil, tipo, nombre, ruta}
            "siguiente": 100,
        }
        self.bloqueos = {}
        self.bloqueo_global = threading.Lock()
        self.fallar_insert_archivo_n = None   # simula error de BD en el n-ésimo INSERT
        self.inserts_archivo = 0
        self.locks_for_update = 0

    def nuevo_id(self):
        self.estado["siguiente"] += 1
        return self.estado["siguiente"]

    def crear_usuario(self, rol="profesional", estado="activo"):
        uid = self.nuevo_id()
        self.estado["usuarios"][uid] = {"rol": rol, "estado": estado, "correo": f"u{uid}@prueba.cl"}
        if rol == "profesional":
            self.estado["perfiles"][uid] = self.nuevo_id()
        return uid

    def crear_token(self, uid, revocada=False, expirada=False):
        token = f"token-{uid}-{self.nuevo_id()}"
        h = hashlib.sha256(token.encode()).hexdigest()
        self.estado["sesiones"][h] = {"id_usuario": uid, "revocada": revocada, "expirada": expirada}
        return token

    def archivos_de(self, id_perfil, tipo=None):
        return [a for a in self.estado["archivos"]
                if a["id_perfil"] == id_perfil and (tipo is None or a["tipo"] == tipo)]

    # Motor ------------------------------------------------------------------
    def connect(self):
        return Conexion(self, transaccion=False)

    def begin(self):
        return Conexion(self, transaccion=True)


class Conexion:
    def __init__(self, bd, transaccion):
        self.bd = bd
        self.transaccion = transaccion
        self.bloqueo = None

    def __enter__(self):
        self.deshacer = []   # ROLLBACK: solo deshace los cambios de esta transacción
        return self

    def __exit__(self, tipo, valor, tb):
        if self.transaccion and tipo is not None:
            for accion in reversed(self.deshacer):
                accion()
        if self.bloqueo is not None:
            self.bloqueo.release()
        return False

    def execute(self, sql, p=None):
        p = p or {}
        s = " ".join(str(sql).split())
        e = self.bd.estado

        if "FROM sesiones s" in s:
            ses = e["sesiones"].get(p["token_hash"])
            if not ses or ses["revocada"] or ses["expirada"]:
                return Resultado([])
            u = e["usuarios"][ses["id_usuario"]]
            return Resultado([{
                "id_usuario": ses["id_usuario"], "rol": u["rol"], "estado": u["estado"],
                "id_perfil_profesional": e["perfiles"].get(ses["id_usuario"]),
            }])

        if s.startswith("INSERT INTO sesiones"):
            e["sesiones"][p["token_hash"]] = {"id_usuario": p["id_usuario"], "revocada": False, "expirada": False}
            self.deshacer.append(lambda h=p["token_hash"]: e["sesiones"].pop(h, None))
            return Resultado()

        if s.startswith("UPDATE sesiones"):
            if p["token_hash"] in e["sesiones"]:
                e["sesiones"][p["token_hash"]]["revocada"] = True
            return Resultado()

        if "FOR UPDATE" in s:
            assert self.transaccion, "FOR UPDATE fuera de transacción"
            self.bd.locks_for_update += 1
            with self.bd.bloqueo_global:
                lock = self.bd.bloqueos.setdefault(p["id_perfil"], threading.Lock())
            lock.acquire()
            self.bloqueo = lock
            return Resultado([{"id_perfil_profesional": p["id_perfil"]}])

        if s.startswith("SELECT tipo_archivo, COUNT(*)"):
            conteo = {}
            for a in self.bd.archivos_de(p["id_perfil"]):
                if a["tipo"] in (p["comprobante"], p["foto"]):
                    conteo[a["tipo"]] = conteo.get(a["tipo"], 0) + 1
            time.sleep(0.05)   # ensancha la ventana de carrera en la prueba de concurrencia
            return Resultado([{"tipo_archivo": t, "cantidad": n} for t, n in conteo.items()])

        if s.startswith("INSERT INTO archivos_profesional"):
            assert self.transaccion
            self.bd.inserts_archivo += 1
            if self.bd.fallar_insert_archivo_n == self.bd.inserts_archivo:
                raise RuntimeError("fallo simulado de MariaDB")
            fila = {"id_perfil": p["id_perfil"], "tipo": p["tipo"],
                    "nombre": p["nombre"], "ruta": p["ruta"]}
            e["archivos"].append(fila)
            self.deshacer.append(lambda f=fila: e["archivos"].remove(f))
            return Resultado()

        # Registro de profesional
        if s.startswith("INSERT INTO usuarios"):
            uid = self.bd.nuevo_id()
            e["usuarios"][uid] = {"rol": "profesional", "estado": "activo", "correo": p["correo"]}
            self.deshacer.append(lambda u=uid: e["usuarios"].pop(u, None))
            return Resultado(lastrowid=uid)
        if s.startswith("INSERT INTO perfiles_profesional"):
            pid = self.bd.nuevo_id()
            e["perfiles"][p["id_usuario"]] = pid
            self.deshacer.append(lambda u=p["id_usuario"]: e["perfiles"].pop(u, None))
            return Resultado(lastrowid=pid)
        if s.startswith("INSERT INTO verificaciones_profesional") or s.startswith("INSERT INTO direcciones"):
            return Resultado()

        raise AssertionError(f"Consulta no prevista en la prueba: {s[:120]}")


# ---------------------------------------------------------------------------
# Carga de main.py en una carpeta temporal (para no crear uploads/ en el repo)
# ---------------------------------------------------------------------------

@pytest.fixture
def entorno():
    tmp = Path(tempfile.mkdtemp(prefix="vecired_prueba_"))
    shutil.copy(REPO / "backend" / "main.py", tmp / "main.py")
    bd = BD()
    modulo_bd = types.ModuleType("database")
    modulo_bd.engine = bd
    sys.modules["database"] = modulo_bd
    spec = importlib.util.spec_from_file_location("main_prueba", tmp / "main.py")
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    yield main, bd, tmp / "uploads" / "profesionales"
    shutil.rmtree(tmp, ignore_errors=True)


class Archivo:
    def __init__(self, nombre, contenido):
        self.filename = nombre
        self._c = contenido

    async def read(self, n=-1):
        return self._c if n < 0 else self._c[:n]


def subir(main, id_usuario, token=None, comprobante=None, fotos=None, cabecera=None):
    auth = cabecera if cabecera is not None else (f"Bearer {token}" if token else None)
    return asyncio.run(main.subir_archivos_profesional(
        id_usuario=id_usuario, comprobante=comprobante,
        fotos_trabajos=fotos or [], authorization=auth))


def espera_error(main, codigo, *a, **k):
    with pytest.raises(main.HTTPException) as e:
        subir(main, *a, **k)
    assert e.value.status_code == codigo, e.value.detail
    return e.value


def nada_guardado(bd, carpeta, id_perfil=None):
    if id_perfil is None:
        assert bd.estado["archivos"] == []
    else:
        assert bd.archivos_de(id_perfil) == []
    assert list(carpeta.glob("*")) == []


# ---------------------------------------------------------------------------
# Pruebas
# ---------------------------------------------------------------------------

def test_01_sin_token(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    espera_error(main, 401, a, fotos=[Archivo("f.png", PNG)])
    nada_guardado(bd, carpeta)


def test_02_token_inventado(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    espera_error(main, 401, a, token="abc123", fotos=[Archivo("f.png", PNG)])
    nada_guardado(bd, carpeta)


@pytest.mark.parametrize("cabecera", ["Token {t}", "Bearer ", "Bearer", "{t}"])
def test_03_cabecera_mal_formada(entorno, cabecera):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    t = bd.crear_token(a)
    espera_error(main, 401, a, cabecera=cabecera.format(t=t), fotos=[Archivo("f.png", PNG)])
    nada_guardado(bd, carpeta)


def test_04_a_sube_al_perfil_de_b(entorno):
    main, bd, carpeta = entorno
    a, b = bd.crear_usuario(), bd.crear_usuario()
    ta = bd.crear_token(a)
    err = espera_error(main, 403, b, token=ta, fotos=[Archivo("f.png", PNG)])
    assert "otro perfil" in err.detail
    nada_guardado(bd, carpeta)


def test_05_id_inexistente(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    espera_error(main, 403, 999999, token=bd.crear_token(a), fotos=[Archivo("f.png", PNG)])
    nada_guardado(bd, carpeta)


def test_06_vecino(entorno):
    main, bd, carpeta = entorno
    v = bd.crear_usuario(rol="vecino")
    a = bd.crear_usuario()
    tv = bd.crear_token(v)
    espera_error(main, 403, v, token=tv, fotos=[Archivo("f.png", PNG)])
    espera_error(main, 403, a, token=tv, fotos=[Archivo("f.png", PNG)])
    nada_guardado(bd, carpeta)


def test_07_token_revocado_y_expirado(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    espera_error(main, 401, a, token=bd.crear_token(a, revocada=True), fotos=[Archivo("f.png", PNG)])
    espera_error(main, 401, a, token=bd.crear_token(a, expirada=True), fotos=[Archivo("f.png", PNG)])
    nada_guardado(bd, carpeta)


def test_07b_logout_revoca(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    t = bd.crear_token(a)
    main.cerrar_sesion(authorization=f"Bearer {t}")
    espera_error(main, 401, a, token=t, fotos=[Archivo("f.png", PNG)])
    nada_guardado(bd, carpeta)


def test_08_cuenta_bloqueada(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario(estado="bloqueado")
    espera_error(main, 403, a, token=bd.crear_token(a), fotos=[Archivo("f.png", PNG)])
    nada_guardado(bd, carpeta)


def test_09_a_sube_a_su_perfil(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    pa = bd.estado["perfiles"][a]
    r = subir(main, a, token=bd.crear_token(a),
              comprobante=Archivo("titulo.pdf", PDF),
              fotos=[Archivo("f1.png", PNG), Archivo("f2.jpg", JPG)])
    assert r["cantidad"] == 3
    assert len(bd.archivos_de(pa, "certificado")) == 1
    assert len(bd.archivos_de(pa, "fotografia_trabajo")) == 2
    assert len(list(carpeta.glob("*"))) == 3
    for fila in bd.archivos_de(pa):
        assert (carpeta.parent.parent / fila["ruta"]).is_file()
        # El lector público existente acepta las rutas que genera la subida
        if fila["tipo"] == "fotografia_trabajo":
            assert main.RUTA_FOTO_PERFIL.match(fila["ruta"])


def test_09b_subida_correcta_no_toca_otro_perfil(entorno):
    main, bd, carpeta = entorno
    a, b = bd.crear_usuario(), bd.crear_usuario()
    subir(main, a, token=bd.crear_token(a), fotos=[Archivo("f.png", PNG)])
    assert bd.archivos_de(bd.estado["perfiles"][b]) == []


@pytest.mark.parametrize("nombre,contenido", [
    ("falsa.png", b"esto es texto, no una imagen"),
    ("falsa.jpg", PNG),
    ("falso.pdf", PNG),
])
def test_11_contenido_no_coincide(entorno, nombre, contenido):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    t = bd.crear_token(a)
    if nombre.endswith(".pdf"):
        err = espera_error(main, 400, a, token=t, comprobante=Archivo(nombre, contenido))
    else:
        err = espera_error(main, 400, a, token=t, fotos=[Archivo(nombre, contenido)])
    assert "no coincide" in err.detail
    nada_guardado(bd, carpeta)


def test_11b_un_archivo_malo_anula_todo_el_envio(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    espera_error(main, 400, a, token=bd.crear_token(a),
                 fotos=[Archivo("ok.png", PNG), Archivo("mala.png", b"texto")])
    nada_guardado(bd, carpeta)


@pytest.mark.parametrize("nombre", ["virus.exe", "anim.gif", "sin_extension", "foto.pdf"])
def test_12_tipo_no_permitido_en_fotos(entorno, nombre):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    espera_error(main, 400, a, token=bd.crear_token(a), fotos=[Archivo(nombre, PDF)])
    nada_guardado(bd, carpeta)


def test_13_archivo_grande_y_vacio(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    t = bd.crear_token(a)
    grande = PNG + b"\x00" * (5 * 1024 * 1024)
    espera_error(main, 400, a, token=t, fotos=[Archivo("g.png", grande)])
    espera_error(main, 400, a, token=t, fotos=[Archivo("v.png", b"")])
    nada_guardado(bd, carpeta)


def test_14_mas_de_6_por_envio(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    espera_error(main, 400, a, token=bd.crear_token(a),
                 fotos=[Archivo(f"f{i}.png", PNG) for i in range(7)])
    nada_guardado(bd, carpeta)


def test_15_limite_total_12_fotos(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    pa = bd.estado["perfiles"][a]
    t = bd.crear_token(a)
    subir(main, a, token=t, fotos=[Archivo(f"a{i}.png", PNG) for i in range(6)])
    subir(main, a, token=t, fotos=[Archivo(f"b{i}.png", PNG) for i in range(6)])
    assert len(bd.archivos_de(pa, "fotografia_trabajo")) == 12
    err = espera_error(main, 400, a, token=t, fotos=[Archivo("c.png", PNG)])
    assert "12" in err.detail
    assert len(bd.archivos_de(pa, "fotografia_trabajo")) == 12
    assert len(list(carpeta.glob("*"))) == 12


def test_15b_limite_total_3_comprobantes(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    pa = bd.estado["perfiles"][a]
    t = bd.crear_token(a)
    for i in range(3):
        subir(main, a, token=t, comprobante=Archivo(f"c{i}.pdf", PDF))
    err = espera_error(main, 400, a, token=t, comprobante=Archivo("c4.pdf", PDF))
    assert "3" in err.detail
    assert len(bd.archivos_de(pa, "certificado")) == 3


def test_15c_limite_rechaza_sin_escribir_parcialmente(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    pa = bd.estado["perfiles"][a]
    t = bd.crear_token(a)
    subir(main, a, token=t, fotos=[Archivo(f"a{i}.png", PNG) for i in range(6)])
    subir(main, a, token=t, fotos=[Archivo(f"b{i}.png", PNG) for i in range(4)])
    # 10 existentes + 3 nuevas = 13 > 12: se rechaza el envío completo
    espera_error(main, 400, a, token=t, fotos=[Archivo(f"c{i}.png", PNG) for i in range(3)])
    assert len(bd.archivos_de(pa, "fotografia_trabajo")) == 10
    assert len(list(carpeta.glob("*"))) == 10


def test_16_subidas_simultaneas_no_superan_el_limite(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    pa = bd.estado["perfiles"][a]
    t = bd.crear_token(a)
    subir(main, a, token=t, fotos=[Archivo(f"a{i}.png", PNG) for i in range(6)])

    async def dos_a_la_vez():
        envio = lambda p: main.subir_archivos_profesional(
            id_usuario=a, comprobante=None, authorization=f"Bearer {t}",
            fotos_trabajos=[Archivo(f"{p}{i}.png", PNG) for i in range(4)])
        return await asyncio.gather(envio("x"), envio("y"), return_exceptions=True)

    resultados = asyncio.run(dos_a_la_vez())
    ok = [r for r in resultados if isinstance(r, dict)]
    errores = [r for r in resultados if isinstance(r, main.HTTPException)]
    assert len(ok) == 1 and len(errores) == 1 and errores[0].status_code == 400
    assert len(bd.archivos_de(pa, "fotografia_trabajo")) == 10
    assert len(list(carpeta.glob("*"))) == 10


def test_16b_fallo_de_bd_borra_archivos_escritos(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    bd.fallar_insert_archivo_n = 2
    espera_error(main, 500, a, token=bd.crear_token(a),
                 fotos=[Archivo("f1.png", PNG), Archivo("f2.png", PNG)])
    nada_guardado(bd, carpeta)


def test_17_registro_profesional_devuelve_token_que_sirve_para_subir(entorno):
    main, bd, carpeta = entorno
    datos = main.RegistroProfesional(
        nombre="Prueba Uno", correo="prueba.uno@ejemplo.cl", telefono="+56 9 1111 2222",
        password="clave-de-prueba", direccion="Calle 1", barrio="Centro",
        tipo_profesional="certificado", especialidad="Gasfitería", rut="11.111.111-1")
    r = main.registrar_profesional(datos)
    assert isinstance(r["token"], str) and len(r["token"]) >= 40
    h = hashlib.sha256(r["token"].encode()).hexdigest()
    assert bd.estado["sesiones"][h]["id_usuario"] == r["id_usuario"]

    sub = subir(main, r["id_usuario"], token=r["token"],
                comprobante=Archivo("cert.pdf", PDF), fotos=[Archivo("f.png", PNG)])
    assert sub["cantidad"] == 2

    # El token del registro no sirve para el perfil de otra persona
    otro = bd.crear_usuario()
    espera_error(main, 403, otro, token=r["token"], fotos=[Archivo("f.png", PNG)])


def test_17b_registro_revierte_si_falla_la_sesion(entorno, monkeypatch):
    main, bd, carpeta = entorno

    def falla(*a, **k):
        raise RuntimeError("fallo simulado al crear la sesión")

    monkeypatch.setattr(main, "crear_sesion", falla)
    datos = main.RegistroProfesional(
        nombre="Prueba Dos", correo="prueba.dos@ejemplo.cl", telefono="+56 9 3333 4444",
        password="clave-de-prueba", direccion="Calle 2", barrio="Centro",
        tipo_profesional="experiencia", especialidad="Pintura", rut="22.222.222-2")
    usuarios_antes = dict(bd.estado["usuarios"])
    with pytest.raises(main.HTTPException) as e:
        main.registrar_profesional(datos)
    assert e.value.status_code == 500
    assert bd.estado["usuarios"] == usuarios_antes     # ROLLBACK: no quedó usuario a medias


def test_19_crear_sesion_sin_conexion_sigue_funcionando(entorno):
    main, bd, carpeta = entorno
    a = bd.crear_usuario()
    t = main.crear_sesion(a)
    assert main.profesional_desde_token(f"Bearer {t}")["id_usuario"] == a
