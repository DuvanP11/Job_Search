#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Proveedor Claude (Anthropic) con el SDK oficial `anthropic`.

Credenciales: ANTHROPIC_API_KEY (o ANTHROPIC_AUTH_TOKEN). Nunca se guardan en la base.
Modelo: ANTHROPIC_MODEL o el que se elija por tarea en /autoaplicar/ia.
Esfuerzo de razonamiento: ANTHROPIC_EFFORT (low | medium | high | xhigh | max).

Notas de la API actual:
* Los modelos Claude 5.x razonan siempre (thinking adaptativo) y los tokens de
  razonamiento cuentan dentro de `max_tokens`; por eso se reserva un mínimo
  holgado aunque quien llama pida 250 tokens. Solo se cobra lo que se usa.
* `temperature` ya no se acepta con valores distintos del predeterminado: se
  ignora el parámetro `temperatura` del contrato común.
* En Opus/Sonnet/Fable se activa el respaldo del servidor (`fallbacks`) para
  que una negativa del clasificador de seguridad no deje la tarea sin respuesta.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from .base import AIError, AIProvider

logger = logging.getLogger(__name__)

MODELO_POR_DEFECTO = 'claude-haiku-5-5'
MIN_MAX_TOKENS = 16000
_EFFORTS = {'low', 'medium', 'high', 'xhigh', 'max'}
_CON_FALLBACK = ('claude-opus-5', 'claude-sonnet-5', 'claude-fable-5')
_BETA_FALLBACK = 'server-side-fallback-2026-07-01'


def _sdk():
    try:
        import anthropic  # noqa: WPS433 (import perezoso: la web funciona sin el paquete)
    except ImportError:
        return None
    return anthropic


class AnthropicProvider(AIProvider):
    clave = 'anthropic'
    nombre = 'Anthropic (Claude)'

    def __init__(self, modelo: Optional[str] = None, api_key: Optional[str] = None,
                 effort: Optional[str] = None, cliente=None):
        self.api_key = api_key or os.getenv('ANTHROPIC_API_KEY', '')
        self.auth_token = os.getenv('ANTHROPIC_AUTH_TOKEN', '')
        effort = (effort or os.getenv('ANTHROPIC_EFFORT') or 'low').strip().lower()
        self.effort = effort if effort in _EFFORTS else 'low'
        self._cliente = cliente
        super().__init__(modelo or os.getenv('ANTHROPIC_MODEL'))

    def modelo_por_defecto(self) -> str:
        return MODELO_POR_DEFECTO

    def configurado(self) -> bool:
        if self._cliente is not None:
            return True
        return bool(self.api_key or self.auth_token) and _sdk() is not None

    def _client(self):
        if self._cliente is None:
            sdk = _sdk()
            if sdk is None:
                raise AIError('Falta el paquete "anthropic" (pip install anthropic)')
            kw = {'max_retries': 2, 'timeout': 180.0}
            if self.api_key:
                kw['api_key'] = self.api_key
            self._cliente = sdk.Anthropic(**kw)
        return self._cliente

    def disponible(self) -> bool:
        """Consulta gratuita a la API de modelos: valida la clave y el nombre del modelo."""
        if not self.configurado():
            return False
        try:
            self._client().with_options(timeout=8.0, max_retries=0).models.retrieve(self.modelo)
            return True
        except Exception as exc:  # noqa: BLE001 — disponible() nunca lanza
            logger.info('Claude no disponible: %s', type(exc).__name__)
            return False

    def generar(self, prompt, sistema='', json_mode=False, max_tokens=1500, temperatura=0.2):
        sdk = _sdk()
        if sdk is None and self._cliente is None:
            raise AIError('Falta el paquete "anthropic" (pip install anthropic)')
        if not self.configurado():
            raise AIError('Falta ANTHROPIC_API_KEY')
        if json_mode:
            sistema = (sistema + '\n\n' if sistema else '') + \
                'Responde únicamente con un objeto JSON válido, sin texto antes ni después.'
        params = {
            'model': self.modelo,
            'max_tokens': max(int(max_tokens or 0), MIN_MAX_TOKENS),
            'messages': [{'role': 'user', 'content': prompt}],
            'output_config': {'effort': self.effort},
        }
        if sistema:
            params['system'] = sistema
        cliente = self._client()
        try:
            if self.modelo.startswith(_CON_FALLBACK):
                resp = cliente.beta.messages.create(betas=[_BETA_FALLBACK], fallbacks='default', **params)
            else:
                resp = cliente.messages.create(**params)
        except Exception as exc:  # noqa: BLE001 — se traduce a AIError abajo
            raise _traducir_error(exc, sdk) from exc

        if resp.stop_reason == 'refusal':
            raise AIError('Claude declinó responder (refusal)')
        if resp.stop_reason == 'max_tokens':
            raise AIError('Respuesta truncada por max_tokens')
        return ''.join(b.text for b in resp.content if getattr(b, 'type', '') == 'text')


def _traducir_error(exc: Exception, sdk) -> AIError:
    if sdk is not None:
        if isinstance(exc, sdk.AuthenticationError):
            return AIError('Clave de Anthropic inválida (401)')
        if isinstance(exc, sdk.PermissionDeniedError):
            return AIError('La clave no tiene permiso para este modelo (403)')
        if isinstance(exc, sdk.NotFoundError):
            return AIError('Modelo de Claude no encontrado (404)')
        if isinstance(exc, sdk.RateLimitError):
            return AIError('Cuota o límite de peticiones agotado (429)')
        if isinstance(exc, sdk.BadRequestError):
            return AIError(f'Petición rechazada (400): {getattr(exc, "message", exc)}'[:300])
        if isinstance(exc, sdk.APIStatusError):
            return AIError(f'Error de Anthropic HTTP {exc.status_code}')
        if isinstance(exc, sdk.APIConnectionError):
            return AIError('No se pudo conectar con Anthropic')
    return AIError(f'Error llamando a Claude ({type(exc).__name__})')
