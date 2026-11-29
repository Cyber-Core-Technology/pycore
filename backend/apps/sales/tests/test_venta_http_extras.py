"""La juntura entre el mostrador y el servidor, para la venta.

Las demás pruebas de extras y de envase llaman a `VentaService` **directo**,
y por eso ninguna vio lo que esto persigue: `extras` y `omitir_cargo_extra`
los mandaba el navegador desde siempre, el servicio los leía desde siempre,
y en medio el serializer no los declaraba — así que DRF los tiraba sin un
error, sin un aviso y sin una línea en el log.

Las dos consecuencias eran dinero, y en sentidos opuestos:

- el extra se pintaba en el ticket y sumaba en la pantalla («Extra leche
  ×1 +$5.00», total $30), y la venta se guardaba en $25, sin su renglón y
  sin descontar la leche que de verdad salió del almacén;
- el depósito de envase se cobraba SIEMPRE, también cuando el cajero lo
  había quitado porque el cliente traía su casco — y también cuando nunca
  lo encendió, porque la línea nace con el cargo apagado: la pantalla decía
  $34.50 y el cliente pagaba $46.50.

Es el mismo defecto que ya costó los datos SAT del producto y el `modo`
contra `modo_activo`: cada mitad está bien por su lado y en medio no hay
nadie. Mientras el borde se simule en el navegador y se salte en el backend,
lo único que cuida la juntura es una prueba que vaya por HTTP de verdad.
"""
from decimal import Decimal

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.inventory.models import Inventario
from apps.inventory.services.producto_extra_service import ProductoExtraService
from apps.sales.models import DetalleVenta, Venta

pytestmark = pytest.mark.django_db(transaction=True)


def _producto(empresa, sucursal, unidad, nombre, precio, stock=None, costo=10.0, **extra):
    from apps.inventory.services import MovimientoService, ProductoService
    prod = ProductoService().crear(empresa, {
        'nombre': nombre, 'tipo': 'producto', 'unidad_medida': unidad,
        'precio_venta': Decimal(str(precio)), 'maneja_inventario': stock is not None,
        **extra,
    })
    if stock:
        MovimientoService().registrar_entrada(
            empresa=empresa, sucursal=sucursal, producto=prod,
            cantidad=Decimal(str(stock)), costo_unitario=costo,
            tipo_referencia='ajuste', referencia_id='seed',
        )
    return prod


@pytest.fixture
def api(empresa_pres, usuario_pres):
    """Un cliente HTTP que pasa los middlewares de billing.

    Nada de esto es decoración, y las dos cosas se aprendieron en verde:

    - `tipo_cuenta='demo'`, o el middleware de suscripción contesta **402**
      antes de que la petición llegue a la vista.
    - `modulos_override`, y NO confiar en que el plan traiga `ventas`. El
      gating lee los planes de una **caché de proceso** que sobrevive entre
      pruebas mientras `transaction=True` trunca las tablas: corriendo este
      archivo solo pasaba, y detrás de cualquier otro contestaba 403
      `module_not_in_plan`. El override manda sobre el plan y deja la prueba
      midiendo lo suyo —el serializer— en vez de la facturación.
    """
    empresa_pres.tipo_cuenta = 'demo'
    empresa_pres.modulos_override = {'ventas': True, 'inventario': True}
    empresa_pres.save(update_fields=['tipo_cuenta', 'modulos_override'])
    # El claim `empresa_id` es el del login real: sin él `TenantMiddleware`
    # no conoce la empresa y `SucursalMiddleware` se salta sus comprobaciones.
    token = RefreshToken.for_user(usuario_pres)
    token['empresa_id'] = str(usuario_pres.empresa_id)
    c = APIClient(HTTP_HOST='localhost')
    c.credentials(HTTP_AUTHORIZATION=f'Bearer {token.access_token}')
    return c


@pytest.fixture
def cafe(empresa_pres, sucursal_pres, pieza):
    return _producto(empresa_pres, sucursal_pres, pieza, 'Café para llevar', 25, stock=50)


@pytest.fixture
def leche(empresa_pres, sucursal_pres, pieza):
    return _producto(empresa_pres, sucursal_pres, pieza, 'Leche entera', 30, stock=20, costo=18.0)


@pytest.fixture
def extra_leche(empresa_pres, cafe, leche):
    return ProductoExtraService().crear(empresa_pres, cafe, {
        'insumo': str(leche.id), 'nombre': 'Extra leche',
        'cantidad': '1', 'precio': '5',
    })


def _cobrar(api, sucursal, items):
    r = api.post('/api/v1/sales/ventas/', {
        'id_sucursal': str(sucursal.id_sucursal),
        'metodo_pago': 'efectivo', 'monto_recibido': 10000,
        'items': items,
    }, format='json')
    assert r.status_code in (200, 201), r.content[:400]
    return Venta.objects.get(id_venta=r.data['id_venta'])


def test_el_extra_llega_hasta_la_venta(api, sucursal_pres, cafe, leche, extra_leche):
    """Lo que el cajero ve en el ticket es lo que se cobra y lo que se descuenta."""
    antes = Inventario.objects.get(producto=leche, sucursal=sucursal_pres).stock_actual
    venta = _cobrar(api, sucursal_pres, [{
        'id_producto': str(cafe.id), 'cantidad': '1',
        'extras': [{'id_extra': str(extra_leche.id), 'veces': 1}],
    }])

    extras = DetalleVenta.objects.filter(venta=venta, es_extra=True)
    assert extras.count() == 1, 'el extra no llegó: el serializer lo tiró'
    assert extras.first().producto_id == leche.id
    assert venta.total == Decimal('30.00')

    despues = Inventario.objects.get(producto=leche, sucursal=sucursal_pres).stock_actual
    assert despues == antes - Decimal('1'), 'el extra no descontó su insumo'


def test_sin_pedir_el_extra_no_se_cobra(api, sucursal_pres, cafe, extra_leche):
    venta = _cobrar(api, sucursal_pres, [{'id_producto': str(cafe.id), 'cantidad': '1'}])
    assert not DetalleVenta.objects.filter(venta=venta, es_extra=True).exists()
    assert venta.total == Decimal('25.00')


def test_el_envase_no_se_cobra_si_el_cajero_lo_quita(api, empresa_pres, sucursal_pres, pieza):
    """Y ésta es la mitad que cobraba de más.

    La línea nace con el cargo APAGADO en el mostrador, así que el caso
    normal —nadie tocó el interruptor— es justo el que el servidor cobraba.
    """
    refresco = _producto(
        empresa_pres, sucursal_pres, pieza, 'Refresco retornable 2 lt', 34.50,
        stock=30, cargo_extra_nombre='Depósito de envase',
        cargo_extra_monto=Decimal('12'),
    )
    venta = _cobrar(api, sucursal_pres, [{
        'id_producto': str(refresco.id), 'cantidad': '1', 'omitir_cargo_extra': True,
    }])
    assert not DetalleVenta.objects.filter(venta=venta, es_cargo_extra=True).exists(), \
        'el depósito se cobró aunque el cajero lo había quitado'
    assert venta.total == Decimal('34.50')


def test_el_envase_se_cobra_cuando_el_cajero_lo_pone(api, empresa_pres, sucursal_pres, pieza):
    refresco = _producto(
        empresa_pres, sucursal_pres, pieza, 'Refresco retornable 2 lt', 34.50,
        stock=30, cargo_extra_nombre='Depósito de envase',
        cargo_extra_monto=Decimal('12'),
    )
    venta = _cobrar(api, sucursal_pres, [{
        'id_producto': str(refresco.id), 'cantidad': '1', 'omitir_cargo_extra': False,
    }])
    cargo = DetalleVenta.objects.filter(venta=venta, es_cargo_extra=True)
    assert cargo.count() == 1
    assert venta.total == Decimal('46.50')
