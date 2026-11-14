"""Script generador de Base de Datos de Prueba para Adia Mobile.

Siembra datos realistas de:
1. Negocio / Empresa con Código de Vinculación.
2. Cuenta de Dueño (Admin) y sesión activa inicial.
3. Operadores / Empleados (activos y uno suspendido para pruebas de seguridad).
4. Billeteras maestras con saldos en USD y VES.
5. Historial de Operaciones Cambiarias FX (Compra/Venta de Divisas).
6. Transacciones comerciales multimoneda (Pago Móvil, Efectivo USD, Zelle, Egresos).
7. Extractos bancarios y movimientos de banco para pruebas de Conciliación.
"""

from datetime import datetime, timedelta
import os
import sys

# Agregar raíz al path
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from src.database.database import (
    inicializar_bd,
    obtener_conexion_bd,
    guardar_configuracion,
    extraer_sufijo_referencia,
)
from src.core.security import hash_password, hash_pin, generar_token_sesion
from src.core.session import SessionManager


def sembrar_base_datos_prueba():
    print("🚀 Creando y sembrando base de datos de prueba para Adia...")
    inicializar_bd(forzar=True)

    conn = obtener_conexion_bd()
    cursor = conn.cursor()

    # 1. Limpieza de tablas previas respetando Foreign Keys
    cursor.execute("PRAGMA foreign_keys = OFF;")
    tablas = [
        "movimientos_banco",
        "fx_transactions",
        "transacciones",
        "sesion_activa",
        "empleados",
        "usuarios_admin",
        "negocios",
        "wallets",
        "configuracion",
    ]
    for t in tablas:
        cursor.execute(f"DELETE FROM {t};")
    cursor.execute("PRAGMA foreign_keys = ON;")
    conn.commit()

    ahora = datetime.now()
    hoy_str = ahora.strftime("%Y-%m-%d")
    ayer_str = (ahora - timedelta(days=1)).strftime("%Y-%m-%d")
    anteayer_str = (ahora - timedelta(days=2)).strftime("%Y-%m-%d")

    # 2. Configuración General del Sistema y Tasas BCV
    tasa_bcv_usd = 56.50
    tasa_bcv_eur = 61.20
    guardar_configuracion("tasa_bcv_usd", str(tasa_bcv_usd))
    guardar_configuracion("tasa_bcv_eur", str(tasa_bcv_eur))
    guardar_configuracion("tasa_bcv_fecha", hoy_str)
    guardar_configuracion("nombre_negocio", "Farmacia y Variedades La Milagrosa, C.A.")
    guardar_configuracion("rif_negocio", "J-40512890-3")

    # 3. Empresa / Negocio
    cursor.execute(
        """
        INSERT INTO negocios (id, nombre_comercio, rif, codigo_vinculacion, direccion, telefono, creado_en)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            1,
            "Farmacia y Variedades La Milagrosa, C.A.",
            "J-40512890-3",
            "ADIA-7788",
            "Av. Bolívar, C.C. Las Américas, Local 14, Caracas",
            "0414-1234567",
            ahora.isoformat(),
        ),
    )

    # 4. Dueño / Administrador
    pwd_admin_hash = hash_password("admin123")
    cursor.execute(
        """
        INSERT INTO usuarios_admin (id, negocio_id, nombre, email, password_hash, rol, activo, creado_en, ultimo_acceso)
        VALUES (?, ?, ?, ?, ?, 'ADMIN', 1, ?, ?)
        """,
        (
            1,
            1,
            "Alejandro Salazar (Dueño)",
            "admin@adia.com",
            pwd_admin_hash,
            ahora.isoformat(),
            ahora.isoformat(),
        ),
    )

    # 5. Empleados / Operadores de Caja
    pin_carlos = hash_pin("1234")
    pin_valeria = hash_pin("5678")
    pin_pedro = hash_pin("9999")

    cursor.execute(
        """
        INSERT INTO empleados (id, negocio_id, nombre, pin_hash, rol, activo, creado_en, ultimo_acceso)
        VALUES 
        (1, 1, 'Carlos Mendoza (Cajero A)', ?, 'EMPLEADO', 1, ?, ?),
        (2, 1, 'Valeria Gómez (Cajera B)', ?, 'EMPLEADO', 1, ?, ?),
        (3, 1, 'Pedro Infante (Suspendido)', ?, 'EMPLEADO', 0, ?, ?)
        """,
        (
            pin_carlos, ahora.isoformat(), ahora.isoformat(),
            pin_valeria, ahora.isoformat(), ahora.isoformat(),
            pin_pedro, ahora.isoformat(), ahora.isoformat(),
        ),
    )

    # 6. Sesión Activa Inicial (Iniciada como Dueño/Admin para apertura inmediata)
    token = generar_token_sesion()
    cursor.execute(
        """
        INSERT INTO sesion_activa (
            token_sesion, tipo_usuario, usuario_id, negocio_id, nombre_usuario,
            email_o_alias, codigo_negocio, nombre_negocio, rol, fecha_inicio
        ) VALUES (?, 'ADMIN', 1, 1, 'Alejandro Salazar (Dueño)', 'admin@adia.com', 'ADIA-7788',
                  'Farmacia y Variedades La Milagrosa, C.A.', 'ADMIN', ?)
        """,
        (token, ahora.isoformat()),
    )

    # 7. Billeteras Maestras con Saldos de Tesorería
    # Saldo Efectivo: $1,240.00
    # Saldo Zelle: $850.00
    # Saldo Banco VES: Bs. 142,380.00 (≈ $2,520 USD @ 56.50)
    # Total Dólares = $2,090.00 | Patrimonio Consolidado = $4,610.00
    wallets_data = [
        ("e1280414-e6b7-532d-b0d8-ab52a56aa8bb", "Caja Efectivo USD", "cash_usd", "USD", 1240.00),
        ("ca708537-134f-5183-b432-a16281087f11", "Zelle / Digital", "digital_usd", "USD", 850.00),
        ("4087c3c5-917c-5da1-b3a1-16c12094f031", "Bancos Pago Móvil", "bank_ves", "VES", 142380.00),
    ]
    for wid, wname, wtype, wcurr, wbal in wallets_data:
        cursor.execute(
            """
            INSERT INTO wallets (id, name, type, currency, balance, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (wid, wname, wtype, wcurr, wbal, ahora.isoformat()),
        )

    # 8. Operaciones Cambiarias FX (Tesorería FX)
    cursor.execute(
        """
        INSERT INTO fx_transactions (
            id, operation_type, usd_amount, exchange_rate, ves_amount,
            source_wallet_id, target_wallet_id, notes, reference_pago_movil, created_at
        ) VALUES 
        (1, 'SELL_USD', 200.0, 57.00, 11400.0, 'cash_usd', 'bank_ves', 'Venta efectivo a proveedor para reponer Bs en banco', 'PM-994411', ?),
        (2, 'BUY_USD', 150.0, 56.50, 8475.0, 'bank_ves', 'digital_usd', 'Compra de Zelle a cliente habitual', 'PM-552233', ?),
        (3, 'SELL_USD', 100.0, 56.80, 5680.0, 'cash_usd', 'bank_ves', 'Cobertura cambiaria semanal', 'PM-331188', ?)
        """,
        (
            (ahora - timedelta(days=2)).isoformat(),
            (ahora - timedelta(days=1)).isoformat(),
            ahora.isoformat(),
        ),
    )

    # 9. Movimientos Bancarios Oficiales (Extracto Bancario en Bs. de Banco de Venezuela y Banesco)
    movimientos_banco_demo = [
        # Conciliados con comprobantes de hoy
        (1, hoy_str, "009412", "9412", "PAGO MOVIL DE MARIANA TORRES", 2825.00, "CREDITO", "Banco de Venezuela", 142380.00, 0, 1, 2, hoy_str),
        (2, hoy_str, "001844", "1844", "PAGO MOVIL DE CLIENTE MOSTRADOR", 1412.50, "CREDITO", "Banco de Venezuela", 139555.00, 0, 1, 1, hoy_str),
        # Comisiones bancarias
        (3, hoy_str, "COM-01", "0001", "COMISION PAGO MOVIL INTERBANCARIO", 4.50, "DEBITO", "Banco de Venezuela", 138142.50, 1, 0, None, hoy_str),
        (4, hoy_str, "COM-02", "0002", "MANTENIMIENTO MENSUAL CUENTA", 15.00, "DEBITO", "Banco de Venezuela", 138138.00, 1, 0, None, hoy_str),
        # Abono Huérfano (Transferencia bancaria recibida que no tiene comprobante comercial registrado)
        (5, hoy_str, "773322", "3322", "TRANSF DIRECTA TERCEROS INVERSIONES SUR", 1850.00, "CREDITO", "Banco de Venezuela", 138153.00, 0, 0, None, hoy_str),
        # Conciliados de días anteriores
        (6, ayer_str, "884123", "4123", "PAGO MOVIL FARMACIA POPULAR", 5650.00, "CREDITO", "Banco de Venezuela", 136303.00, 0, 1, 3, ayer_str),
        (7, anteayer_str, "551240", "1240", "PAGO MOVIL DROGUERIA NIZA", 4237.50, "CREDITO", "Banesco", 130653.00, 0, 1, 4, anteayer_str),
    ]

    for mb in movimientos_banco_demo:
        cursor.execute(
            """
            INSERT INTO movimientos_banco (
                id, fecha, referencia, referencia_sufijo, descripcion, monto_bs,
                tipo, banco, saldo_posterior, es_comision, conciliado, transaccion_id, fecha_carga, negocio_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            mb,
        )

    # 10. Transacciones Comerciales Multimoneda
    transacciones_demo = [
        # --- VENTAS DE HOY ---
        {
            "id": 1,
            "fecha": hoy_str,
            "referencia": "001844",
            "origen": "Cliente Mostrador",
            "monto_bs": 1412.50,
            "monto_usd": 25.00,
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "VES",
            "descripcion": "Medicamentos generales",
            "estado_conciliacion": "CONCILIADO",
            "banco_movimiento_id": 2,
            "fecha_conciliado": hoy_str,
            "wallet_id": "bank_ves",
            "tipo_cobro": "pago_movil",
            "creado_por_id": 1,
            "creado_por_rol": "EMPLEADO",
        },
        {
            "id": 2,
            "fecha": hoy_str,
            "referencia": "009412",
            "origen": "Mariana Torres",
            "monto_bs": 2825.00,
            "monto_usd": 50.00,
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "VES",
            "descripcion": "Antialérgicos y vitaminas",
            "estado_conciliacion": "CONCILIADO",
            "banco_movimiento_id": 1,
            "fecha_conciliado": hoy_str,
            "wallet_id": "bank_ves",
            "tipo_cobro": "pago_movil",
            "creado_por_id": 1,
            "creado_por_rol": "EMPLEADO",
        },
        {
            "id": 3,
            "fecha": hoy_str,
            "referencia": "EFEC-261112001",
            "origen": "Carlos Pérez",
            "monto_bs": 2260.00,
            "monto_usd": 40.00,
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "USD",
            "descripcion": "Pago en billete de 50 (se dio vuelto)",
            "estado_conciliacion": "PENDIENTE",
            "banco_movimiento_id": None,
            "fecha_conciliado": None,
            "wallet_id": "cash_usd",
            "tipo_cobro": "cash_usd",
            "creado_por_id": 1,
            "creado_por_rol": "EMPLEADO",
        },
        {
            "id": 4,
            "fecha": hoy_str,
            "referencia": "EFEC-261112002",
            "origen": "Luisa Martínez",
            "monto_bs": 847.50,
            "monto_usd": 15.00,
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "USD",
            "descripcion": "Cosméticos y analgésicos",
            "estado_conciliacion": "PENDIENTE",
            "banco_movimiento_id": None,
            "fecha_conciliado": None,
            "wallet_id": "cash_usd",
            "tipo_cobro": "cash_usd",
            "creado_por_id": 2,
            "creado_por_rol": "EMPLEADO",
        },
        {
            "id": 5,
            "fecha": hoy_str,
            "referencia": "ZELLE-77192",
            "origen": "Gabriel Mendoza",
            "monto_bs": 3672.50,
            "monto_usd": 65.00,
            "banco": "Zelle",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "USD",
            "descripcion": "Tratamiento dermatológico completo",
            "estado_conciliacion": "PENDIENTE",
            "banco_movimiento_id": None,
            "fecha_conciliado": None,
            "wallet_id": "digital_usd",
            "tipo_cobro": "digital_usd",
            "creado_por_id": 1,
            "creado_por_rol": "ADMIN",
        },
        {
            "id": 6,
            "fecha": hoy_str,
            "referencia": "004819",
            "origen": "Inversiones San José",
            "monto_bs": 3955.00,
            "monto_usd": 70.00,
            "banco": "Banco Mercantil",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "VES",
            "descripcion": "Insumos quirúrgicos y alcohol",
            "estado_conciliacion": "PENDIENTE",
            "banco_movimiento_id": None,
            "fecha_conciliado": None,
            "wallet_id": "bank_ves",
            "tipo_cobro": "pago_movil",
            "creado_por_id": 2,
            "creado_por_rol": "EMPLEADO",
        },
        {
            "id": 7,
            "fecha": hoy_str,
            "referencia": "EGR-00142",
            "origen": "Distribuidora de Bolsas El Rey",
            "monto_bs": 450.00,
            "monto_usd": 7.96,
            "banco": "Banco de Venezuela",
            "tipo": "Egreso",
            "categoria": "Operativos / Oficina",
            "moneda": "VES",
            "descripcion": "Compra de bolsas plásticas y cinta de embalaje",
            "estado_conciliacion": "PENDIENTE",
            "banco_movimiento_id": None,
            "fecha_conciliado": None,
            "wallet_id": "bank_ves",
            "tipo_cobro": "pago_movil",
            "creado_por_id": 1,
            "creado_por_rol": "EMPLEADO",
        },
        # --- VENTAS DE DÍAS ANTERIORES ---
        {
            "id": 8,
            "fecha": ayer_str,
            "referencia": "884123",
            "origen": "Farmacia Popular",
            "monto_bs": 5650.00,
            "monto_usd": 100.00,
            "banco": "Banco de Venezuela",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "VES",
            "descripcion": "Antibióticos y soluciones",
            "estado_conciliacion": "CONCILIADO",
            "banco_movimiento_id": 6,
            "fecha_conciliado": ayer_str,
            "wallet_id": "bank_ves",
            "tipo_cobro": "pago_movil",
            "creado_por_id": 1,
            "creado_por_rol": "ADMIN",
        },
        {
            "id": 9,
            "fecha": anteayer_str,
            "referencia": "551240",
            "origen": "Droguería Niza",
            "monto_bs": 4237.50,
            "monto_usd": 75.00,
            "banco": "Banesco",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "VES",
            "descripcion": "Jarabe pediátrico e higiene",
            "estado_conciliacion": "CONCILIADO",
            "banco_movimiento_id": 7,
            "fecha_conciliado": anteayer_str,
            "wallet_id": "bank_ves",
            "tipo_cobro": "pago_movil",
            "creado_por_id": 1,
            "creado_por_rol": "EMPLEADO",
        },
        {
            "id": 10,
            "fecha": anteayer_str,
            "referencia": "EFEC-HIST-01",
            "origen": "Cliente Particular",
            "monto_bs": 2825.00,
            "monto_usd": 50.00,
            "banco": "Caja Efectivo USD",
            "tipo": "Ingreso",
            "categoria": "Ventas / Facturación",
            "moneda": "USD",
            "descripcion": "Medicinas de control cardiovascular",
            "estado_conciliacion": "PENDIENTE",
            "banco_movimiento_id": None,
            "fecha_conciliado": None,
            "wallet_id": "cash_usd",
            "tipo_cobro": "cash_usd",
            "creado_por_id": 2,
            "creado_por_rol": "EMPLEADO",
        },
    ]

    for tx in transacciones_demo:
        sufijo = extraer_sufijo_referencia(tx["referencia"])
        cursor.execute(
            """
            INSERT INTO transacciones (
                id, fecha, referencia, referencia_sufijo, origen, monto_bs, monto_usd,
                banco, tipo, categoria, moneda, descripcion, estado_conciliacion,
                banco_movimiento_id, fecha_conciliado, wallet_id, tipo_cobro,
                negocio_id, creado_por_id, creado_por_rol, fecha_registro
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (
                tx["id"],
                tx["fecha"],
                tx["referencia"],
                sufijo,
                tx["origen"],
                tx["monto_bs"],
                tx["monto_usd"],
                tx["banco"],
                tx["tipo"],
                tx["categoria"],
                tx["moneda"],
                tx["descripcion"],
                tx["estado_conciliacion"],
                tx["banco_movimiento_id"],
                tx["fecha_conciliado"],
                tx["wallet_id"],
                tx["tipo_cobro"],
                tx["creado_por_id"],
                tx["creado_por_rol"],
                f"{tx['fecha']} 10:30:00",
            ),
        )

    conn.commit()
    conn.close()

    print("\n✅ ¡Base de datos de prueba creada y sembrada con éxito!")
    print("----------------------------------------------------------------")
    print("🏢 Empresa: Farmacia y Variedades La Milagrosa, C.A.")
    print("🔑 Código de Negocio: ADIA-7788")
    print("----------------------------------------------------------------")
    print("👤 Administrador (Dueño):")
    print("   • Email: admin@adia.com")
    print("   • Password: admin123")
    print("   • (Sesión activa configurada automáticamente por defecto)")
    print("----------------------------------------------------------------")
    print("👥 Operadores / Cajeros de Prueba:")
    print("   • Carlos Mendoza: PIN 1234 (Activo - Turno A)")
    print("   • Valeria Gómez:  PIN 5678 (Activo - Turno B)")
    print("   • Pedro Infante:  PIN 9999 (Suspendido para pruebas)")
    print("----------------------------------------------------------------")
    print("💰 Saldos en Billeteras (Tesorería):")
    print("   • Caja Efectivo USD:  $ 1,240.00")
    print("   • Zelle / Digital:    $ 850.00")
    print("   • Banco VES:          Bs. 142,380.00 (≈ $2,520 USD @ 56.50)")
    print("   • Total Dólares Disp: $ 2,090.00")
    print("   • Patrimonio Total:   $ 4,610.00")
    print("----------------------------------------------------------------")
    print("📊 Transacciones Sembradas: 10 comprobantes comerciales")
    print("🏦 Movimientos Bancarios:   7 movimientos oficiales")
    print("💱 Operaciones FX:          3 registros de compra/venta")
    print("----------------------------------------------------------------")


if __name__ == "__main__":
    sembrar_base_datos_prueba()
