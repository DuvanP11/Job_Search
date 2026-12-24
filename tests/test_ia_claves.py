"""Claves de API guardadas desde /autoaplicar/ia: cifradas, compartidas web↔worker y nunca expuestas."""
import pytest

from autoapply.ai import AIRouter, router_para_usuario
from autoapply.ai.claves import (borrar_clave, claves_descifradas, guardar_clave, resumen_claves, validar_clave)
from autoapply.storage import Store, reset_store_for_tests

CLAVE = 'sk-ant-api03-' + 'x' * 30 + 'WXYZ'


@pytest.fixture
def store(tmp_path, monkeypatch):
    for v in ('ANTHROPIC_API_KEY', 'AUTOAPPLY_SECRETS_KEY', 'AI_PROVIDER_ORDER'):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv('DATABASE_URL', 'postgresql://usuario:secreto@ep-a-pooler.neon.tech/neondb?sslmode=require')
    s = Store(data_dir=str(tmp_path), database_url='')
    reset_store_for_tests(s)
    yield s
    reset_store_for_tests(None)


def test_se_guarda_cifrada_y_solo_se_ven_4_caracteres(store):
    guardar_clave(store, 'u', 'anthropic', CLAVE)
    crudo = str(store.get('settings', 'u', 'ia_claves'))
    assert CLAVE not in crudo                                    # nunca en claro en la base
    assert claves_descifradas(store, 'u') == {'anthropic': CLAVE}
    r = resumen_claves(store, 'u')['anthropic']
    assert r['origen'] == 'guardada' and r['final'] == 'WXYZ' and CLAVE not in str(r)


def test_web_y_worker_derivan_la_misma_clave_con_o_sin_pooler(store, monkeypatch):
    guardar_clave(store, 'u', 'anthropic', CLAVE)
    monkeypatch.setenv('DATABASE_URL', 'postgres://usuario:secreto@ep-a.neon.tech/neondb')   # otro host/prefijo
    assert claves_descifradas(store, 'u') == {'anthropic': CLAVE}


def test_si_cambia_la_contrasena_queda_ilegible_sin_romper(store, monkeypatch):
    guardar_clave(store, 'u', 'anthropic', CLAVE)
    monkeypatch.setenv('DATABASE_URL', 'postgresql://usuario:otra@ep-a.neon.tech/neondb')
    assert claves_descifradas(store, 'u') == {}
    assert resumen_claves(store, 'u')['anthropic']['origen'] == 'ilegible'


def test_borrar(store):
    guardar_clave(store, 'u', 'anthropic', CLAVE)
    borrar_clave(store, 'u', 'anthropic')
    assert claves_descifradas(store, 'u') == {} and resumen_claves(store, 'u')['anthropic']['origen'] == 'ninguna'


@pytest.mark.parametrize('prov,clave', [('anthropic', 'sk-or-123456789012345678901'), ('anthropic', 'sk-ant- con espacio 1234567'),
                                        ('openai', 'corta'), ('ollama', 'sk-' + 'x' * 30)])
def test_formato_invalido(prov, clave):
    assert validar_clave(prov, clave)


def test_router_usa_clave_guardada_y_principal(store):
    guardar_clave(store, 'u', 'anthropic', CLAVE)
    store.save('settings', 'u', {'id': 'ia', 'tareas': {}, 'principal': 'anthropic'})
    r = router_para_usuario(store, 'u')
    assert r.orden_por_defecto()[0] == 'anthropic'
    prov = r._orden('matching')[0]   # pylint: disable=protected-access
    assert prov.clave == 'anthropic' and prov.api_key == CLAVE


def test_principal_desconocido_se_ignora(monkeypatch):
    monkeypatch.setenv('AI_PROVIDER_ORDER', 'openrouter')
    assert AIRouter(principal='inventado').orden_por_defecto() == ['openrouter']


# ------------------------------------------------------------------- rutas

@pytest.fixture
def cliente(store):
    import app as modulo
    modulo.app.config['TESTING'] = True
    c = modulo.app.test_client()
    with c.session_transaction() as s:
        s['user_id'] = 'u-test'
    return c


def test_ruta_guarda_y_la_pagina_no_muestra_la_clave(cliente, store, monkeypatch):
    from autoapply.ai import anthropic_provider
    monkeypatch.setattr(anthropic_provider.AnthropicProvider, 'disponible', lambda self: False)  # sin red
    r = cliente.post('/autoaplicar/ia/claves', data={'proveedor': 'anthropic', 'clave': CLAVE, 'accion': 'guardar'})
    assert r.status_code == 302
    assert claves_descifradas(store, 'u-test') == {'anthropic': CLAVE}
    pagina = cliente.get('/autoaplicar/ia').get_data(as_text=True)
    assert CLAVE not in pagina and '····WXYZ' in pagina


def test_ruta_rechaza_proveedor_desconocido(cliente):
    assert cliente.post('/autoaplicar/ia/claves', data={'proveedor': 'x', 'clave': CLAVE}).status_code == 400


def test_ruta_guarda_principal(cliente, store):
    cliente.post('/autoaplicar/ia', data={'principal': 'anthropic'})
    assert store.get('settings', 'u-test', 'ia')['principal'] == 'anthropic'
