#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Claves de API guardadas desde la pantalla de IA, cifradas en la base de datos.

* Se guardan por usuario, cifradas con Fernet. Nunca se devuelven a la web en claro:
  la interfaz solo ve los 4 últimos caracteres.
* La clave de cifrado es compartida por la web y el worker sin configurar nada:
  se deriva de AUTOAPPLY_SECRETS_KEY si existe; si no, de las credenciales de
  DATABASE_URL (usuario, contraseña y nombre de la base), que ambos procesos ya
  tienen. Sin DATABASE_URL (desarrollo local) se usa un archivo de clave en la
  carpeta de datos.
* Protege las claves si se filtra un volcado o respaldo de la base sin sus
  credenciales. Si cambias la contraseña de la base, las claves guardadas dejan
  de poder descifrarse y hay que guardarlas otra vez (se avisa en la pantalla).
* Una clave guardada aquí tiene prioridad sobre la variable de entorno.
"""

from __future__ import annotations

import base64
import logging
import os
from datetime import datetime, timezone
from typing import Dict, Optional
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)

PROVEEDORES_CON_CLAVE = {
    'anthropic': {'nombre': 'Anthropic (Claude)', 'prefijo': 'sk-ant-', 'env': 'ANTHROPIC_API_KEY',
                  'donde': 'https://platform.claude.com/settings/keys'},
    'openrouter': {'nombre': 'OpenRouter', 'prefijo': 'sk-or-', 'env': 'OPENROUTER_API_KEY',
                   'donde': 'https://openrouter.ai/settings/keys'},
    'openai': {'nombre': 'OpenAI', 'prefijo': 'sk-', 'env': 'OPENAI_API_KEY',
               'donde': 'https://platform.openai.com/api-keys'},
}
_REGISTRO = 'ia_claves'
_INFO = b'autoapply-ia-claves-v1'


def _material(store) -> bytes:
    propio = os.getenv('AUTOAPPLY_SECRETS_KEY', '')
    if propio:
        return propio.encode()
    url = os.getenv('DATABASE_URL', '')
    if url:
        p = urlsplit(url)
        # Sin host ni parámetros: la URL con pooler y sin pooler deriva la misma clave.
        return f"{unquote(p.username or '')}|{unquote(p.password or '')}|{p.path.lstrip('/')}".encode()
    ruta = os.path.join(getattr(store, 'data_dir', None) or os.path.join('data', 'autoapply'), '.ia_claves_key')
    if not os.path.exists(ruta):
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, 'wb') as fh:
            fh.write(base64.urlsafe_b64encode(os.urandom(32)))
    with open(ruta, 'rb') as fh:
        return fh.read().strip()


def _fernet(store):
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    clave = HKDF(algorithm=hashes.SHA256(), length=32, salt=b'autoapply', info=_INFO).derive(_material(store))
    return Fernet(base64.urlsafe_b64encode(clave))


def _leer(store, owner) -> Dict[str, Dict[str, str]]:
    return {k: v for k, v in ((store.get('settings', owner, _REGISTRO) or {}).get('claves') or {}).items()
            if k in PROVEEDORES_CON_CLAVE and isinstance(v, dict)}


def validar_clave(proveedor: str, clave: str) -> Optional[str]:
    """Mensaje de error, o None si el formato es aceptable."""
    info = PROVEEDORES_CON_CLAVE.get(proveedor)
    if not info:
        return 'Proveedor desconocido.'
    if not (20 <= len(clave) <= 300) or any(c.isspace() for c in clave):
        return 'La clave no tiene un formato válido (sin espacios, entre 20 y 300 caracteres).'
    if not clave.startswith(info['prefijo']):
        return f"Las claves de {info['nombre']} empiezan por {info['prefijo']}"
    return None


def guardar_clave(store, owner, proveedor: str, clave: str) -> None:
    clave = clave.strip()
    error = validar_clave(proveedor, clave)
    if error:
        raise ValueError(error)
    actuales = _leer(store, owner)
    actuales[proveedor] = {'cifrada': _fernet(store).encrypt(clave.encode()).decode(), 'final': clave[-4:],
                           'guardada_en': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    store.save('settings', owner, {'id': _REGISTRO, 'claves': actuales})


def borrar_clave(store, owner, proveedor: str) -> None:
    actuales = _leer(store, owner)
    if actuales.pop(proveedor, None) is not None:
        store.save('settings', owner, {'id': _REGISTRO, 'claves': actuales})


def claves_descifradas(store, owner) -> Dict[str, str]:
    """Solo para construir proveedores en el servidor. Nunca enviar a la plantilla."""
    guardadas = _leer(store, owner)
    if not guardadas:
        return {}
    from cryptography.fernet import InvalidToken
    f = _fernet(store)
    salida = {}
    for prov, d in guardadas.items():
        try:
            salida[prov] = f.decrypt(d['cifrada'].encode()).decode()
        except (InvalidToken, KeyError, ValueError):
            logger.warning('No se pudo descifrar la clave guardada de %s (¿cambió la contraseña de la base?)', prov)
    return salida


def resumen_claves(store, owner) -> Dict[str, Dict[str, str]]:
    """Lo que puede ver la interfaz: origen de la clave y sus 4 últimos caracteres."""
    guardadas, legibles = _leer(store, owner), claves_descifradas(store, owner)
    salida = {}
    for prov, info in PROVEEDORES_CON_CLAVE.items():
        if prov in guardadas:
            ok = prov in legibles
            salida[prov] = {'origen': 'guardada' if ok else 'ilegible', 'final': guardadas[prov].get('final', ''),
                            'fecha': guardadas[prov].get('guardada_en', '')[:10]}
        elif os.getenv(info['env']):
            salida[prov] = {'origen': 'entorno', 'final': '', 'fecha': ''}
        else:
            salida[prov] = {'origen': 'ninguna', 'final': '', 'fecha': ''}
        salida[prov].update(nombre=info['nombre'], donde=info['donde'], prefijo=info['prefijo'], env=info['env'])
    return salida
