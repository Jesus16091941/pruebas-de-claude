"""Sustituto mínimo de FastAPI para ejecutar la lógica de main.py sin red.

Solo se prueba la lógica de las funciones (autenticación, propiedad, límites,
firmas, limpieza). El análisis HTTP real de FastAPI no se ejecuta aquí.
"""


class HTTPException(Exception):
    def __init__(self, status_code, detail=None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class FastAPI:
    def __init__(self, *a, **k):
        self.rutas = {}

    def add_middleware(self, *a, **k):
        pass

    def _registrar(self, metodo, ruta):
        def deco(fn):
            self.rutas[(metodo, ruta)] = fn
            return fn
        return deco

    def get(self, ruta, **k):
        return self._registrar("GET", ruta)

    def post(self, ruta, **k):
        return self._registrar("POST", ruta)

    def put(self, ruta, **k):
        return self._registrar("PUT", ruta)


def File(default=None, **k):
    return default


def Form(default=None, **k):
    return default


def Header(default=None, **k):
    return default


class UploadFile:
    pass


class Response:
    def __init__(self, status_code=200, **k):
        self.status_code = status_code
