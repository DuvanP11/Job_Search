"""Muestra qué ve el worker en la base de datos (latido, usuarios y tareas en cola).

    .venv\\Scripts\\python scripts\\diagnostico_worker.py

Usa la DATABASE_URL del entorno. No imprime ni la URL ni datos personales.
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
logging.disable(logging.CRITICAL)

from autoapply.cola import COLECCION, ColaTrabajo  # noqa: E402
from autoapply.storage import get_store  # noqa: E402

store = get_store()
print('Almacenamiento:', 'PostgreSQL' if store.persistente else 'JSON local (NO es la base de Vercel)')
lat = store.get('worker_state', '_sistema', 'latido') or {}
print('Latido guardado:', lat.get('ts') or 'ninguno', '| worker:', lat.get('worker') or '-')
print('Usuarios con perfil:', len(store.owners('profiles')))
cola = ColaTrabajo(store)
for owner in store.owners(COLECCION):
    for t in cola.listar(owner):
        print(f"  tarea {t.get('accion')}: estado={t.get('estado')} intentos={t.get('intentos')} "
              f"error={(t.get('ultimo_error') or '')[:120]}")

# Qué base es exactamente y qué contiene (solo conteos).
if store.persistente:
    from sqlalchemy import text
    from autoapply.storage import TABLA
    with store._pg.engine.connect() as conn:  # pylint: disable=protected-access
        base, esquema = conn.execute(text('select current_database(), current_schema()')).one()
        print(f'Base de datos: {base} | esquema: {esquema}')
        try:
            print('Cuentas de usuario (tabla users):', conn.execute(text('select count(*) from users')).scalar())
        except Exception:  # noqa: BLE001
            print('Cuentas de usuario: la tabla users no existe aquí')
        filas = conn.execute(text(f'select collection, count(*) from {TABLA} group by 1 order by 1')).all()
        print('Registros de Auto Apply:', ', '.join(f'{c}={n}' for c, n in filas) or 'ninguno')
