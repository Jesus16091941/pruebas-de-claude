class _Texto(str):
    pass


def text(sql):
    return _Texto(sql)


def create_engine(*a, **k):
    return None
