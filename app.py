"""
Sistema de Gestión de Proveedores, Pedidos y Facturación
Negocio: Panadería San Michell
Autora: Débora
Tecnologías: Python + Flask + SQLite3
"""

import calendar
import json
import os
import re
import sqlite3
import time
import urllib.request
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify

app = Flask(__name__)
# Clave secreta necesaria en Flask para mostrar mensajes alerta (flash messages) en la interfaz
app.secret_key = "san_michell_clave_secreta_universidad"

DB_NAME = "san_michell.db"
LOCAL_BACKUP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "san_michell_respaldo.json")
CLOUD_BACKUP_URL = os.environ.get(
    "SAN_MICHELL_CLOUD_URL",
    "https://textdb.dev/api/data/panaderia-san-michell-db-v1-debora"
)
_ULTIMA_CONSULTA_NUBE = 0.0


@app.after_request
def add_no_cache_headers(response):
    """
    Evita que el navegador guarde en caché páginas antiguas al agregar, modificar o eliminar proveedores/facturas.
    """
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def get_db_connection():
    """
    Crea y retorna una conexión a la base de datos SQLite.
    Usamos sqlite3.Row para poder acceder a las columnas por su nombre (ej: factura['monto'])
    como si fueran diccionarios, lo que hace el código mucho más legible.
    """
    conn = sqlite3.connect(DB_NAME, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def obtener_version_datos(conn):
    row = conn.execute("SELECT valor FROM meta_estado WHERE clave = 'version_datos'").fetchone()
    try:
        return int(row["valor"]) if row else 0
    except (ValueError, TypeError):
        return 0


def actualizar_version_datos(conn):
    actual = obtener_version_datos(conn)
    nuevo_ts = max(actual + 1, int(datetime.now().timestamp() * 1000))
    conn.execute(
        "INSERT OR REPLACE INTO meta_estado (clave, valor) VALUES ('version_datos', ?)",
        (str(nuevo_ts),)
    )
    return nuevo_ts


def exportar_estado_completo(conn):
    dists = [dict(r) for r in conn.execute("SELECT * FROM distribuidores ORDER BY id ASC").fetchall()]
    facts = [dict(r) for r in conn.execute("SELECT * FROM facturas ORDER BY id ASC").fetchall()]
    ganancias = [dict(r) for r in conn.execute("SELECT * FROM ganancias_diarias ORDER BY fecha ASC, id ASC").fetchall()]
    return {
        "version_datos": obtener_version_datos(conn),
        "distribuidores": dists,
        "facturas": facts,
        "ganancias_diarias": ganancias,
    }


def aplicar_respaldo_en_db(conn, payload):
    """
    Restaura la base de datos desde el respaldo del navegador cuando el contenedor gratuito de Render
    se reinicia por inactividad o despliegue, evitando que se borren los proveedores, facturas o ganancias ingresadas.
    """
    if not isinstance(payload, dict):
        return False
    version_cliente = int(payload.get("version_datos", 0) or 0)
    version_servidor = obtener_version_datos(conn)
    if version_cliente <= version_servidor:
        return False

    dists = payload.get("distribuidores")
    facts = payload.get("facturas")
    ganancias = payload.get("ganancias_diarias", [])
    if not isinstance(dists, list) or not isinstance(facts, list):
        return False
    if not isinstance(ganancias, list):
        ganancias = []

    cursor = conn.cursor()
    cursor.execute("DELETE FROM facturas")
    cursor.execute("DELETE FROM distribuidores")
    cursor.execute("DELETE FROM ganancias_diarias")

    for d in dists:
        cursor.execute("""
            INSERT INTO distribuidores (id, nombre, rut_empresa, telefono, rubro_insumo, fecha_registro)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            d.get("id"),
            d.get("nombre", ""),
            d.get("rut_empresa", ""),
            d.get("telefono", ""),
            d.get("rubro_insumo", ""),
            d.get("fecha_registro", datetime.now().strftime("%Y-%m-%d")),
        ))

    for f in facts:
        cursor.execute("""
            INSERT INTO facturas (id, distribuidor_id, numero_factura, fecha, tipo_frecuencia, detalle_pedido, monto, medio_pago)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            f.get("id"),
            f.get("distribuidor_id"),
            f.get("numero_factura", ""),
            f.get("fecha", ""),
            f.get("tipo_frecuencia", "Diaria"),
            f.get("detalle_pedido", ""),
            int(f.get("monto", 0) or 0),
            f.get("medio_pago", "Efectivo"),
        ))

    for g in ganancias:
        monto_b = max(0, int(g.get("monto_bruto", 0) or 0))
        vales_n = max(0, int(g.get("vales_nulos", 0) or 0))
        total_f = max(0, monto_b - vales_n)
        tipo_t = g.get("tipo_turno", "Completo")
        if tipo_t not in ("Mañana", "Tarde", "Completo"):
            tipo_t = "Completo"
        cursor.execute("""
            INSERT INTO ganancias_diarias (id, fecha, tipo_turno, cajera, monto_bruto, vales_nulos, total_final, observaciones)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            g.get("id"),
            g.get("fecha", ""),
            tipo_t,
            g.get("cajera", ""),
            monto_b,
            vales_n,
            total_f,
            g.get("observaciones", ""),
        ))

    cursor.execute(
        "INSERT OR REPLACE INTO meta_estado (clave, valor) VALUES ('version_datos', ?)",
        (str(version_cliente),)
    )
    cursor.execute(
        "INSERT OR REPLACE INTO meta_estado (clave, valor) VALUES ('semilla_cargada', '1')"
    )
    conn.commit()
    return True


def normalizar_codigo_factura(codigo):
    """
    Normaliza un número de factura para evitar duplicados aunque se escriba con/sin 'F-',
    mayúsculas/minúsculas o espacios adicionales (ej: 'F-10421' y '10421').
    """
    limpio = (codigo or "").strip().upper()
    if not limpio:
        return ""
    sin_prefijo = re.sub(r"^F[\-\s]*", "", limpio).strip()
    return sin_prefijo if sin_prefijo else limpio


def extraer_numeros_factura_individuales(texto_o_lista):
    """
    Recibe un texto (posiblemente separado por comas/barras) o una lista de strings
    y retorna la lista de números de factura limpios manteniendo su formato original.
    """
    if isinstance(texto_o_lista, str):
        partes_crudas = re.split(r"[,;/]+", texto_o_lista)
    else:
        partes_crudas = []
        for item in texto_o_lista:
            partes_crudas.extend(re.split(r"[,;/]+", str(item or "")))
    return [p.strip() for p in partes_crudas if p and p.strip()]


def validar_facturas_no_duplicadas(conn, lista_numeros, excluir_factura_id=None):
    """
    Verifica:
    1) Que en la misma carga no se repita dos veces el mismo número de factura.
    2) Que ninguno de los números de factura exista ya en la base de datos.
    Retorna (es_valido, mensaje_error).
    """
    vistos_en_lote = {}
    for num in lista_numeros:
        norm = normalizar_codigo_factura(num)
        if not norm:
            continue
        if norm in vistos_en_lote:
            return False, f"No se permite ingresar dos veces el mismo número de factura en el registro ('{num}')."
        vistos_en_lote[norm] = num

    if excluir_factura_id is not None:
        filas = conn.execute(
            """
            SELECT f.numero_factura, f.fecha, d.nombre AS distribuidor_nombre
            FROM facturas f
            LEFT JOIN distribuidores d ON f.distribuidor_id = d.id
            WHERE f.id != ?
            """,
            (excluir_factura_id,)
        ).fetchall()
    else:
        filas = conn.execute(
            """
            SELECT f.numero_factura, f.fecha, d.nombre AS distribuidor_nombre
            FROM facturas f
            LEFT JOIN distribuidores d ON f.distribuidor_id = d.id
            """
        ).fetchall()

    existentes = {}
    for fila in filas:
        for num_existente in extraer_numeros_factura_individuales(fila["numero_factura"]):
            norm_ex = normalizar_codigo_factura(num_existente)
            if norm_ex:
                existentes[norm_ex] = {
                    "original": num_existente,
                    "fecha": fila["fecha"],
                    "distribuidor": fila["distribuidor_nombre"] or "Proveedor registrado"
                }

    for num in lista_numeros:
        norm = normalizar_codigo_factura(num)
        if norm in existentes:
            info = existentes[norm]
            return (
                False,
                f"El número de factura '{num}' ya fue ingresado anteriormente ({info['distribuidor']} el {info['fecha']}). No se permite registrar dos veces el mismo número de factura."
            )

    return True, ""


def cargar_respaldo_nube():
    """
    Descarga el respaldo persistente desde la nube para que los proveedores, facturas y ganancias
    se mantengan guardados aunque Render reinicie o redespliegue el contenedor gratuito,
    y para sincronizar automáticamente entre distintos computadores o celulares.
    """
    try:
        req = urllib.request.Request(
            CLOUD_BACKUP_URL,
            headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8").strip()
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict) and "version_datos" in data:
                    return data
    except Exception as e:
        print(f"Aviso: No se pudo leer respaldo en la nube: {e}")

    try:
        if os.path.exists(LOCAL_BACKUP_FILE):
            with open(LOCAL_BACKUP_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and "version_datos" in data:
                    return data
    except Exception:
        pass
    return None


def guardar_respaldo_nube(conn):
    """
    Guarda inmediatamente el estado actual de proveedores, facturas y ganancias diarias en la nube
    cada vez que se ingresa, modifica o elimina un registro.
    """
    global _ULTIMA_CONSULTA_NUBE
    estado = exportar_estado_completo(conn)
    if int(estado.get("version_datos", 0) or 0) <= 1:
        return False
    raw_json = json.dumps(estado, ensure_ascii=True)

    try:
        with open(LOCAL_BACKUP_FILE, "w", encoding="utf-8") as f:
            f.write(raw_json)
    except Exception:
        pass

    try:
        req = urllib.request.Request(
            CLOUD_BACKUP_URL,
            data=raw_json.encode("ascii"),
            headers={
                "Content-Type": "text/plain",
                "User-Agent": "Mozilla/5.0"
            },
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        _ULTIMA_CONSULTA_NUBE = time.time()
        return True
    except Exception as e:
        print(f"Aviso: No se pudo guardar respaldo en la nube: {e}")
        return False


def sincronizar_desde_nube_si_necesario(conn, forzar=False):
    """
    Verifica si existe una versión más reciente en la nube y la restaura en la base SQLite local
    antes de mostrar o modificar datos.
    """
    global _ULTIMA_CONSULTA_NUBE
    ahora = time.time()
    version_local = obtener_version_datos(conn)
    if not forzar and version_local > 1 and (ahora - _ULTIMA_CONSULTA_NUBE) < 5.0:
        return False

    _ULTIMA_CONSULTA_NUBE = ahora
    respaldo_nube = cargar_respaldo_nube()
    if respaldo_nube:
        return aplicar_respaldo_en_db(conn, respaldo_nube)
    return False


def restaurar_desde_formulario_si_necesario(conn):
    sincronizar_desde_nube_si_necesario(conn, forzar=True)
    respaldo_raw = request.form.get("respaldo_cliente", "").strip()
    if not respaldo_raw:
        return
    try:
        payload = json.loads(respaldo_raw)
        if aplicar_respaldo_en_db(conn, payload):
            guardar_respaldo_nube(conn)
    except Exception:
        pass


def init_db():
    """
    Inicializa las tablas en la base de datos si aún no existen.
    Contiene dos tablas principales relacionadas entre sí (Clave Foránea / Foreign Key):
    1. distribuidores: Almacena los proveedores de la panadería.
    2. facturas: Almacena cada factura/pedido asociado a un distribuidor.
    """
    conn = get_db_connection()
    cursor = conn.cursor()

    # Tabla 0: Control de estado y versión para persistencia
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS meta_estado (
            clave TEXT PRIMARY KEY,
            valor TEXT NOT NULL
        )
    """)

    # Tabla 1: Distribuidores
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS distribuidores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre TEXT NOT NULL,
            rut_empresa TEXT,
            telefono TEXT,
            rubro_insumo TEXT NOT NULL,
            fecha_registro TEXT NOT NULL
        )
    """)

    # Tabla 2: Facturas y Pedidos
    # Incluye el tipo_frecuencia ('Diaria', 'Semanal', 'Mensual') y medio_pago ('Efectivo', 'Cheque', 'Transferencia')
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS facturas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            distribuidor_id INTEGER NOT NULL,
            numero_factura TEXT NOT NULL,
            fecha TEXT NOT NULL,
            tipo_frecuencia TEXT NOT NULL CHECK(tipo_frecuencia IN ('Diaria', 'Semanal', 'Mensual')),
            detalle_pedido TEXT NOT NULL,
            monto INTEGER NOT NULL,
            medio_pago TEXT NOT NULL CHECK(medio_pago IN ('Efectivo', 'Cheque', 'Transferencia')),
            FOREIGN KEY (distribuidor_id) REFERENCES distribuidores (id) ON DELETE CASCADE
        )
    """)

    # Tabla 3: Ganancias Diarias (Turno Mañana, Turno Tarde o Turno Completo)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ganancias_diarias (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha TEXT NOT NULL,
            tipo_turno TEXT NOT NULL CHECK(tipo_turno IN ('Mañana', 'Tarde', 'Completo')),
            cajera TEXT NOT NULL,
            monto_bruto INTEGER NOT NULL DEFAULT 0,
            vales_nulos INTEGER NOT NULL DEFAULT 0,
            total_final INTEGER NOT NULL DEFAULT 0,
            observaciones TEXT DEFAULT ''
        )
    """)
    conn.commit()

    # Restaurar primero desde el respaldo persistente en la nube para conservar proveedores, facturas y ganancias
    sincronizar_desde_nube_si_necesario(conn, forzar=True)

    # Insertar semilla solo una vez si no existe ningún respaldo previo en la nube ni en la base local
    semilla = cursor.execute("SELECT valor FROM meta_estado WHERE clave = 'semilla_cargada'").fetchone()
    if not semilla:
        cursor.execute("SELECT COUNT(*) as total FROM distribuidores")
        if cursor.fetchone()["total"] == 0:
            hoy_mes = datetime.now().strftime("%Y-%m")
            distribuidores_iniciales = [
                ("Molinos del Sur S.A.", "76.123.456-8", "+56 9 8765 4321", "Harinas y Levaduras", f"{hoy_mes}-01"),
                ("Lácteos y Mantecas Valle Verde", "77.987.654-3", "+56 9 6543 2109", "Lácteos, Huevos y Manteca", f"{hoy_mes}-01"),
                ("Distribuidora Dulce Pan", "78.444.555-K", "+56 9 5555 1234", "Azúcar, Chocolate y Repostería", f"{hoy_mes}-02"),
            ]
            cursor.executemany("""
                INSERT INTO distribuidores (nombre, rut_empresa, telefono, rubro_insumo, fecha_registro)
                VALUES (?, ?, ?, ?, ?)
            """, distribuidores_iniciales)

            facturas_iniciales = [
                (1, "F-10421", f"{hoy_mes}-03", "Diaria", "10 sacos de harina flor 25kg + 5kg levadura fresca", 245000, "Transferencia"),
                (1, "F-10489", f"{hoy_mes}-10", "Semanal", "25 sacos de harina panadera + mejorador de masa", 580000, "Cheque"),
                (2, "F-8832", f"{hoy_mes}-05", "Diaria", "30 bandejas de huevos + 15kg manteca", 165000, "Efectivo"),
                (2, "F-8910", f"{hoy_mes}-15", "Semanal", "50L leche entera + 20kg queso laminado + crema pastelera", 320000, "Transferencia"),
                (3, "F-3011", f"{hoy_mes}-20", "Mensual", "Pedido mensual insumos pastelería: cobertura chocolate, azúcar flor y esencias", 490000, "Cheque"),
            ]
            cursor.executemany("""
                INSERT INTO facturas (distribuidor_id, numero_factura, fecha, tipo_frecuencia, detalle_pedido, monto, medio_pago)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, facturas_iniciales)

        cursor.execute("INSERT OR REPLACE INTO meta_estado (clave, valor) VALUES ('semilla_cargada', '1')")
        cursor.execute("INSERT OR IGNORE INTO meta_estado (clave, valor) VALUES ('version_datos', '1')")

    conn.commit()
    conn.close()


MESES_ES = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril",
    5: "Mayo", 6: "Junio", 7: "Julio", 8: "Agosto",
    9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre",
}

DIAS_SEMANA_ES = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]


def obtener_info_mes(mes_str):
    """
    A partir de 'YYYY-MM', retorna (mes_valido, nombre_mes_es, total_dias_mes).
    """
    hoy = datetime.now()
    try:
        partes = (mes_str or "").split("-")
        anio = int(partes[0])
        mes = int(partes[1])
        if 1 <= mes <= 12 and 2000 <= anio <= 2100:
            total_dias = calendar.monthrange(anio, mes)[1]
            return f"{anio:04d}-{mes:02d}", f"{MESES_ES[mes]} {anio}", total_dias
    except (ValueError, IndexError, TypeError):
        pass
    total_dias = calendar.monthrange(hoy.year, hoy.month)[1]
    return hoy.strftime("%Y-%m"), f"{MESES_ES[hoy.month]} {hoy.year}", total_dias


def formatear_fecha_legible(fecha_iso):
    """
    Convierte 'YYYY-MM-DD' en (dia_semana, fecha_corta_dd_mm_yyyy, numero_dia).
    """
    try:
        dt = datetime.strptime(fecha_iso, "%Y-%m-%d")
        return DIAS_SEMANA_ES[dt.weekday()], dt.strftime("%d/%m/%Y"), dt.day
    except (ValueError, TypeError):
        return "", fecha_iso or "", 0


def validar_conflicto_turno(conn, fecha, tipo_turno, excluir_id=None):
    """
    Verifica que no haya conflictos de turno en la misma fecha:
    - Si se registra 'Completo', no puede haber ningún turno previo ese día.
    - Si se registra 'Mañana', no puede haber ya un 'Mañana' ni un 'Completo' ese día.
    - Si se registra 'Tarde', no puede haber ya un 'Tarde' ni un 'Completo' ese día.
    """
    if excluir_id is not None:
        existentes = conn.execute(
            "SELECT id, tipo_turno, cajera FROM ganancias_diarias WHERE fecha = ? AND id != ?",
            (fecha, excluir_id)
        ).fetchall()
    else:
        existentes = conn.execute(
            "SELECT id, tipo_turno, cajera FROM ganancias_diarias WHERE fecha = ?",
            (fecha,)
        ).fetchall()

    if not existentes:
        return True, ""

    tipos_existentes = [r["tipo_turno"] for r in existentes]
    if "Completo" in tipos_existentes:
        return False, f"Ya existe un Turno Completo registrado para el día {fecha}. Edítalo o elimínalo si deseas registrar turnos separados."
    if tipo_turno == "Completo":
        return False, f"El día {fecha} ya tiene turno(s) registrado(s) ({', '.join(tipos_existentes)}). Para ingresar Turno Completo elimina primero los turnos de ese día."
    if tipo_turno in tipos_existentes:
        return False, f"Ya existe un Turno {tipo_turno} registrado para el día {fecha}. Puedes editar el registro existente si necesitas corregirlo."

    return True, ""


@app.route("/")
def index():
    """
    Ruta principal (Dashboard).
    Muestra los formularios por pestañas (Diaria, Semanal, Mensual), la gestión de distribuidores,
    las tablas de facturas, el módulo de ganancias diarias por turno/cajera y el balance mensual detallado.
    """
    conn = get_db_connection()
    sincronizar_desde_nube_si_necesario(conn)

    # Mes seleccionado en el filtro para el cierre/comparación de fin de mes (por defecto el mes actual YYYY-MM)
    mes_actual = datetime.now().strftime("%Y-%m")
    mes_filtro, nombre_mes_es, total_dias_mes = obtener_info_mes(request.args.get("mes", mes_actual))
    distribuidor_filtro = request.args.get("distribuidor_id", "todos")
    seccion_activa = request.args.get("seccion", "facturas")
    if seccion_activa not in ("facturas", "ganancias", "resumen"):
        seccion_activa = "facturas"

    # 1. Obtener lista completa de distribuidores
    distribuidores = conn.execute("SELECT * FROM distribuidores ORDER BY nombre ASC").fetchall()

    # 2. Construir consulta de facturas filtradas por el mes seleccionado (todas y opcionalmente por proveedor)
    todas_facturas_mes = conn.execute("""
        SELECT f.*, d.nombre AS distribuidor_nombre, d.rubro_insumo
        FROM facturas f
        JOIN distribuidores d ON f.distribuidor_id = d.id
        WHERE strftime('%Y-%m', f.fecha) = ?
        ORDER BY f.fecha DESC, f.id DESC
    """, (mes_filtro,)).fetchall()

    if distribuidor_filtro != "todos" and distribuidor_filtro.isdigit():
        dist_id_int = int(distribuidor_filtro)
        facturas = [f for f in todas_facturas_mes if f["distribuidor_id"] == dist_id_int]
    else:
        facturas = todas_facturas_mes

    # 3. Separar las facturas según su clasificación manual: Diaria, Semanal, Mensual
    facturas_diarias = [f for f in facturas if f["tipo_frecuencia"] == "Diaria"]
    facturas_semanales = [f for f in facturas if f["tipo_frecuencia"] == "Semanal"]
    facturas_mensuales = [f for f in facturas if f["tipo_frecuencia"] == "Mensual"]

    # 4. Calcular totales para comparar gastos (Diarios vs Semanales vs Mensuales)
    totales_frecuencia = {
        "Diaria": sum(f["monto"] for f in facturas_diarias),
        "Semanal": sum(f["monto"] for f in facturas_semanales),
        "Mensual": sum(f["monto"] for f in facturas_mensuales),
    }
    total_general_mes = sum(totales_frecuencia.values())

    # Totales completos de TODAS las facturas del mes (sin filtro de proveedor) para el Balance Mensual Oficial
    total_gastos_facturas_mes_completo = sum(f["monto"] for f in todas_facturas_mes)
    totales_frecuencia_mes_completo = {
        "Diaria": sum(f["monto"] for f in todas_facturas_mes if f["tipo_frecuencia"] == "Diaria"),
        "Semanal": sum(f["monto"] for f in todas_facturas_mes if f["tipo_frecuencia"] == "Semanal"),
        "Mensual": sum(f["monto"] for f in todas_facturas_mes if f["tipo_frecuencia"] == "Mensual"),
    }
    totales_pago_mes_completo = {
        "Efectivo": sum(f["monto"] for f in todas_facturas_mes if f["medio_pago"] == "Efectivo"),
        "Cheque": sum(f["monto"] for f in todas_facturas_mes if f["medio_pago"] == "Cheque"),
        "Transferencia": sum(f["monto"] for f in todas_facturas_mes if f["medio_pago"] == "Transferencia"),
    }

    # 5. Calcular totales por medio de pago (Efectivo, Cheque, Transferencia)
    totales_pago = {
        "Efectivo": sum(f["monto"] for f in facturas if f["medio_pago"] == "Efectivo"),
        "Cheque": sum(f["monto"] for f in facturas if f["medio_pago"] == "Cheque"),
        "Transferencia": sum(f["monto"] for f in facturas if f["medio_pago"] == "Transferencia"),
    }

    # 6. Comparativa de fin de mes por Distribuidor (Gastos y Pedidos acumulados en el mes)
    comparativa_distribuidores = conn.execute("""
        SELECT 
            d.id,
            d.nombre,
            d.rubro_insumo,
            COUNT(f.id) AS cantidad_pedidos,
            COALESCE(SUM(f.monto), 0) AS total_gastado,
            COALESCE(SUM(CASE WHEN f.tipo_frecuencia = 'Diaria' THEN f.monto ELSE 0 END), 0) AS gasto_diario,
            COALESCE(SUM(CASE WHEN f.tipo_frecuencia = 'Semanal' THEN f.monto ELSE 0 END), 0) AS gasto_semanal,
            COALESCE(SUM(CASE WHEN f.tipo_frecuencia = 'Mensual' THEN f.monto ELSE 0 END), 0) AS gasto_mensual,
            COALESCE(SUM(CASE WHEN f.medio_pago = 'Efectivo' THEN f.monto ELSE 0 END), 0) AS pago_efectivo,
            COALESCE(SUM(CASE WHEN f.medio_pago = 'Cheque' THEN f.monto ELSE 0 END), 0) AS pago_cheque,
            COALESCE(SUM(CASE WHEN f.medio_pago = 'Transferencia' THEN f.monto ELSE 0 END), 0) AS pago_transferencia,
            GROUP_CONCAT(f.numero_factura, ', ') AS lista_numeros_facturas,
            GROUP_CONCAT(f.numero_factura || ' (' || f.detalle_pedido || ')', ' | ') AS resumen_pedidos
        FROM distribuidores d
        LEFT JOIN facturas f ON d.id = f.distribuidor_id AND strftime('%Y-%m', f.fecha) = ?
        GROUP BY d.id
        ORDER BY total_gastado DESC
    """, (mes_filtro,)).fetchall()

    # 7. Ganancias diarias del mes seleccionado (Turno Mañana, Turno Tarde, Turno Completo)
    ganancias_mes = conn.execute("""
        SELECT *
        FROM ganancias_diarias
        WHERE strftime('%Y-%m', fecha) = ?
        ORDER BY fecha ASC,
                 CASE tipo_turno WHEN 'Mañana' THEN 1 WHEN 'Tarde' THEN 2 ELSE 3 END ASC,
                 id ASC
    """, (mes_filtro,)).fetchall()

    # Lista de cajeras históricas para autocompletar en el formulario
    cajeras_sugeridas = [
        r["cajera"] for r in conn.execute(
            "SELECT DISTINCT TRIM(cajera) AS cajera FROM ganancias_diarias WHERE TRIM(cajera) != '' ORDER BY cajera ASC"
        ).fetchall()
    ]

    # Agrupar ganancias por día para tabla diaria detallada y gráficos
    dias_map = {}
    for g in ganancias_mes:
        fecha_g = g["fecha"]
        if fecha_g not in dias_map:
            dia_sem, fecha_legible, num_dia = formatear_fecha_legible(fecha_g)
            dias_map[fecha_g] = {
                "fecha": fecha_g,
                "dia_semana": dia_sem,
                "fecha_legible": fecha_legible,
                "numero_dia": num_dia,
                "manana": None,
                "tarde": None,
                "completo": None,
                "monto_bruto_dia": 0,
                "vales_nulos_dia": 0,
                "total_final_dia": 0,
                "registros": [],
            }
        item_dia = dias_map[fecha_g]
        g_dict = dict(g)
        item_dia["registros"].append(g_dict)
        if g["tipo_turno"] == "Mañana":
            item_dia["manana"] = g_dict
        elif g["tipo_turno"] == "Tarde":
            item_dia["tarde"] = g_dict
        else:
            item_dia["completo"] = g_dict

        item_dia["monto_bruto_dia"] += g["monto_bruto"]
        item_dia["vales_nulos_dia"] += g["vales_nulos"]
        item_dia["total_final_dia"] += g["total_final"]

    ganancias_por_dia = list(dias_map.values())
    ganancias_por_dia_desc = list(reversed(ganancias_por_dia))

    # Totales de ganancias por tipo de turno
    resumen_turnos = {}
    for turno_nombre in ("Mañana", "Tarde", "Completo"):
        lista_t = [g for g in ganancias_mes if g["tipo_turno"] == turno_nombre]
        resumen_turnos[turno_nombre] = {
            "cantidad": len(lista_t),
            "monto_bruto": sum(g["monto_bruto"] for g in lista_t),
            "vales_nulos": sum(g["vales_nulos"] for g in lista_t),
            "total_final": sum(g["total_final"] for g in lista_t),
        }

    total_ganancias_bruto_mes = sum(g["monto_bruto"] for g in ganancias_mes)
    total_vales_nulos_mes = sum(g["vales_nulos"] for g in ganancias_mes)
    total_ganancias_neto_mes = sum(g["total_final"] for g in ganancias_mes)

    # Conteo de días registrados y días completos
    dias_registrados_mes = len(ganancias_por_dia)
    dias_completos_mes = sum(
        1 for d in ganancias_por_dia
        if d["completo"] is not None or (d["manana"] is not None and d["tarde"] is not None)
    )
    promedio_ganancia_diaria = (
        round(total_ganancias_neto_mes / dias_registrados_mes)
        if dias_registrados_mes > 0 else 0
    )

    # Resumen detallado por Cajera en el mes
    cajeras_map = {}
    for g in ganancias_mes:
        nombre_c = (g["cajera"] or "Sin nombre").strip()
        clave_c = nombre_c.lower()
        if clave_c not in cajeras_map:
            cajeras_map[clave_c] = {
                "nombre": nombre_c,
                "turnos_manana": 0,
                "turnos_tarde": 0,
                "turnos_completo": 0,
                "total_turnos": 0,
                "monto_bruto": 0,
                "vales_nulos": 0,
                "total_final": 0,
            }
        c_info = cajeras_map[clave_c]
        c_info["total_turnos"] += 1
        if g["tipo_turno"] == "Mañana":
            c_info["turnos_manana"] += 1
        elif g["tipo_turno"] == "Tarde":
            c_info["turnos_tarde"] += 1
        else:
            c_info["turnos_completo"] += 1
        c_info["monto_bruto"] += g["monto_bruto"]
        c_info["vales_nulos"] += g["vales_nulos"]
        c_info["total_final"] += g["total_final"]

    resumen_cajeras = sorted(cajeras_map.values(), key=lambda x: x["total_final"], reverse=True)

    # Balance Mensual Oficial: Ganancias Netas del Mes - Gastos Totales de Facturas del Mes
    balance_neto_mes = total_ganancias_neto_mes - total_gastos_facturas_mes_completo
    margen_neto_pct = (
        round((balance_neto_mes / total_ganancias_neto_mes) * 100, 1)
        if total_ganancias_neto_mes > 0 else 0.0
    )
    porcentaje_gastos_sobre_ganancias = (
        round((total_gastos_facturas_mes_completo / total_ganancias_neto_mes) * 100, 1)
        if total_ganancias_neto_mes > 0 else 0.0
    )

    fecha_hoy = datetime.now().strftime("%Y-%m-%d")
    fecha_defecto_ganancia = fecha_hoy if mes_filtro == mes_actual else f"{mes_filtro}-01"

    # Meses que tienen facturas o ganancias registradas (accesos directos rápidos)
    meses_facturas_rows = conn.execute("""
        SELECT strftime('%Y-%m', fecha) AS mes, COUNT(*) AS cant_facturas
        FROM facturas
        WHERE LENGTH(fecha) >= 7
        GROUP BY strftime('%Y-%m', fecha)
    """).fetchall()
    meses_ganancias_rows = conn.execute("""
        SELECT strftime('%Y-%m', fecha) AS mes, COUNT(DISTINCT fecha) AS cant_dias
        FROM ganancias_diarias
        WHERE LENGTH(fecha) >= 7
        GROUP BY strftime('%Y-%m', fecha)
    """).fetchall()
    meses_resumen_map = {}
    for r in meses_facturas_rows:
        if r["mes"]:
            _, nom_es, _ = obtener_info_mes(r["mes"])
            meses_resumen_map[r["mes"]] = {
                "mes": r["mes"],
                "nombre": nom_es,
                "facturas": r["cant_facturas"],
                "dias_ganancias": 0,
            }
    for r in meses_ganancias_rows:
        if r["mes"]:
            if r["mes"] not in meses_resumen_map:
                _, nom_es, _ = obtener_info_mes(r["mes"])
                meses_resumen_map[r["mes"]] = {
                    "mes": r["mes"],
                    "nombre": nom_es,
                    "facturas": 0,
                    "dias_ganancias": 0,
                }
            meses_resumen_map[r["mes"]]["dias_ganancias"] = r["cant_dias"]
    meses_con_datos = sorted(meses_resumen_map.values(), key=lambda x: x["mes"], reverse=True)

    estado_respaldo = exportar_estado_completo(conn)
    conn.close()

    return render_template(
        "index.html",
        distribuidores=distribuidores,
        facturas=facturas,
        todas_facturas_mes=todas_facturas_mes,
        facturas_diarias=facturas_diarias,
        facturas_semanales=facturas_semanales,
        facturas_mensuales=facturas_mensuales,
        totales_frecuencia=totales_frecuencia,
        totales_frecuencia_mes_completo=totales_frecuencia_mes_completo,
        total_general_mes=total_general_mes,
        total_gastos_facturas_mes_completo=total_gastos_facturas_mes_completo,
        totales_pago=totales_pago,
        totales_pago_mes_completo=totales_pago_mes_completo,
        comparativa_distribuidores=comparativa_distribuidores,
        ganancias_mes=ganancias_mes,
        ganancias_por_dia=ganancias_por_dia,
        ganancias_por_dia_desc=ganancias_por_dia_desc,
        resumen_turnos=resumen_turnos,
        resumen_cajeras=resumen_cajeras,
        cajeras_sugeridas=cajeras_sugeridas,
        total_ganancias_bruto_mes=total_ganancias_bruto_mes,
        total_vales_nulos_mes=total_vales_nulos_mes,
        total_ganancias_neto_mes=total_ganancias_neto_mes,
        dias_registrados_mes=dias_registrados_mes,
        dias_completos_mes=dias_completos_mes,
        total_dias_mes=total_dias_mes,
        promedio_ganancia_diaria=promedio_ganancia_diaria,
        balance_neto_mes=balance_neto_mes,
        margen_neto_pct=margen_neto_pct,
        porcentaje_gastos_sobre_ganancias=porcentaje_gastos_sobre_ganancias,
        mes_filtro=mes_filtro,
        nombre_mes_es=nombre_mes_es,
        meses_con_datos=meses_con_datos,
        distribuidor_filtro=distribuidor_filtro,
        seccion_activa=seccion_activa,
        fecha_hoy=fecha_hoy,
        fecha_defecto_ganancia=fecha_defecto_ganancia,
        estado_respaldo=estado_respaldo
    )


@app.route("/api/sincronizar", methods=["POST"])
def api_sincronizar():
    """
    Sincroniza automáticamente el respaldo del navegador y la nube con el servidor si el contenedor gratuito
    de Render se reinició tras un período de inactividad o despliegue.
    """
    payload = request.get_json(silent=True) or {}
    conn = get_db_connection()
    sincronizar_desde_nube_si_necesario(conn, forzar=True)
    restaurado = aplicar_respaldo_en_db(conn, payload)
    if restaurado:
        guardar_respaldo_nube(conn)
    estado = exportar_estado_completo(conn)
    conn.close()
    return jsonify({"ok": True, "restaurado": restaurado, "estado": estado})


@app.route("/distribuidor/nuevo", methods=["POST"])
def nuevo_distribuidor():
    """
    Recibe los datos del formulario para registrar un nuevo distribuidor en la base de datos.
    """
    nombre = request.form.get("nombre", "").strip()
    rut_empresa = request.form.get("rut_empresa", "").strip()
    telefono = request.form.get("telefono", "").strip()
    rubro_insumo = request.form.get("rubro_insumo", "").strip()
    fecha_registro = datetime.now().strftime("%Y-%m-%d")

    if not nombre or not rubro_insumo:
        flash("Por favor completa el nombre del distribuidor y su rubro de insumos.", "danger")
        return redirect(url_for("index"))

    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)
    conn.execute("""
        INSERT INTO distribuidores (nombre, rut_empresa, telefono, rubro_insumo, fecha_registro)
        VALUES (?, ?, ?, ?, ?)
    """, (nombre, rut_empresa, telefono, rubro_insumo, fecha_registro))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    flash(f"Distribuidor '{nombre}' agregado correctamente a Panadería San Michell.", "success")
    return redirect(url_for("index"))


@app.route("/factura/nueva", methods=["POST"])
def nueva_factura():
    """
    Recibe los datos de una o varias facturas del mismo proveedor (Diaria, Semanal o Mensual),
    junto con el/los número(s) de factura, detalle del pedido, monto total sumado a cancelar
    y medio de pago (Efectivo, Cheque o Transferencia). Valida que ningún número de factura esté duplicado.
    """
    distribuidor_id = request.form.get("distribuidor_id")
    numeros_lista_form = request.form.getlist("numeros_factura[]")
    montos_indiv_form = request.form.getlist("montos_individuales[]")
    numero_factura_unico = request.form.get("numero_factura", "").strip()

    if numeros_lista_form:
        lista_numeros = extraer_numeros_factura_individuales(numeros_lista_form)
    else:
        lista_numeros = extraer_numeros_factura_individuales(numero_factura_unico)

    numero_factura_final = ", ".join(lista_numeros)
    fecha = request.form.get("fecha", "").strip()
    tipo_frecuencia = request.form.get("tipo_frecuencia", "").strip()
    detalle_pedido = request.form.get("detalle_pedido", "").strip()
    monto = request.form.get("monto", "0").strip()
    medio_pago = request.form.get("medio_pago", "").strip()

    # Si ingresaron montos individuales por cada factura y el monto total está vacío o en 0, sumarlos automáticamente
    suma_individuales = 0
    desglose_montos = []
    if numeros_lista_form and montos_indiv_form:
        for idx, num_raw in enumerate(numeros_lista_form):
            num_clean = (num_raw or "").strip()
            if not num_clean:
                continue
            m_raw = (montos_indiv_form[idx] if idx < len(montos_indiv_form) else "").strip()
            if m_raw:
                try:
                    m_val = int(float(m_raw))
                    if m_val > 0:
                        suma_individuales += m_val
                        desglose_montos.append(f"{num_clean}: ${m_val:,}".replace(",", "."))
                except ValueError:
                    pass

    if (not monto or monto == "0") and suma_individuales > 0:
        monto = str(suma_individuales)

    if not (distribuidor_id and numero_factura_final and fecha and tipo_frecuencia and detalle_pedido and monto and medio_pago):
        flash("Todos los campos de la factura y pedido son obligatorios.", "danger")
        return redirect(url_for("index"))

    try:
        monto_entero = int(float(monto))
        if monto_entero <= 0:
            raise ValueError()
    except ValueError:
        flash("El monto total a cancelar debe ser un valor numérico mayor a 0.", "danger")
        return redirect(url_for("index"))

    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)

    es_valido, msg_error = validar_facturas_no_duplicadas(conn, lista_numeros)
    if not es_valido:
        conn.close()
        mes_redir = fecha[:7] if len(fecha) >= 7 else datetime.now().strftime("%Y-%m")
        flash(msg_error, "danger")
        return redirect(url_for("index", mes=mes_redir))

    if len(lista_numeros) > 1 and desglose_montos and "Desglose:" not in detalle_pedido:
        detalle_pedido = f"{detalle_pedido} (Desglose: {' + '.join(desglose_montos)})"

    conn.execute("""
        INSERT INTO facturas (distribuidor_id, numero_factura, fecha, tipo_frecuencia, detalle_pedido, monto, medio_pago)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (int(distribuidor_id), numero_factura_final, fecha, tipo_frecuencia, detalle_pedido, monto_entero, medio_pago))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    # Redirigir manteniendo el mes de la factura recién ingresada para que el usuario la vea de inmediato
    mes_factura = fecha[:7]
    if len(lista_numeros) > 1:
        flash(f"Se registraron {len(lista_numeros)} facturas ({numero_factura_final}) del mismo proveedor por un monto total sumado de ${monto_entero:,}.".replace(",", "."), "success")
    else:
        flash(f"Factura N° {numero_factura_final} ({tipo_frecuencia}) registrada exitosamente por ${monto_entero:,}.".replace(",", "."), "success")
    return redirect(url_for("index", mes=mes_factura))


@app.route("/factura/editar/<int:factura_id>", methods=["POST"])
def editar_factura(factura_id):
    """
    Permite modificar el detalle del pedido y los datos de una factura ya ingresada,
    validando que el número de factura no se duplique con otra existente.
    """
    distribuidor_id = request.form.get("distribuidor_id")
    numero_factura = request.form.get("numero_factura", "").strip()
    lista_numeros = extraer_numeros_factura_individuales(numero_factura)
    numero_factura_final = ", ".join(lista_numeros)
    fecha = request.form.get("fecha", "").strip()
    tipo_frecuencia = request.form.get("tipo_frecuencia", "").strip()
    detalle_pedido = request.form.get("detalle_pedido", "").strip()
    monto = request.form.get("monto", "0").strip()
    medio_pago = request.form.get("medio_pago", "").strip()

    if not (distribuidor_id and numero_factura_final and fecha and tipo_frecuencia and detalle_pedido and monto and medio_pago):
        flash("Todos los campos de la factura y el detalle del pedido son obligatorios.", "danger")
        return redirect(url_for("index"))

    try:
        monto_entero = int(float(monto))
    except ValueError:
        flash("El monto a cancelar debe ser un valor numérico válido.", "danger")
        return redirect(url_for("index"))

    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)

    es_valido, msg_error = validar_facturas_no_duplicadas(conn, lista_numeros, excluir_factura_id=factura_id)
    if not es_valido:
        conn.close()
        mes_redir = fecha[:7] if len(fecha) >= 7 else datetime.now().strftime("%Y-%m")
        flash(msg_error, "danger")
        return redirect(url_for("index", mes=mes_redir))

    conn.execute("""
        UPDATE facturas
        SET distribuidor_id = ?, numero_factura = ?, fecha = ?, tipo_frecuencia = ?, detalle_pedido = ?, monto = ?, medio_pago = ?
        WHERE id = ?
    """, (int(distribuidor_id), numero_factura_final, fecha, tipo_frecuencia, detalle_pedido, monto_entero, medio_pago, factura_id))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    mes_factura = fecha[:7]
    flash(f"Factura N° {numero_factura_final} actualizada correctamente.", "success")
    return redirect(url_for("index", mes=mes_factura))


@app.route("/factura/eliminar/<int:factura_id>", methods=["POST"])
def eliminar_factura(factura_id):
    """
    Permite eliminar una factura en caso de error de digitación.
    """
    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)
    conn.execute("DELETE FROM facturas WHERE id = ?", (factura_id,))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    flash("Factura eliminada correctamente.", "warning")
    return redirect(url_for("index"))


@app.route("/distribuidor/editar/<int:distribuidor_id>", methods=["POST"])
def editar_distribuidor(distribuidor_id):
    """
    Permite modificar los datos de un proveedor/distribuidor ya registrado.
    """
    nombre = request.form.get("nombre", "").strip()
    rut_empresa = request.form.get("rut_empresa", "").strip()
    telefono = request.form.get("telefono", "").strip()
    rubro_insumo = request.form.get("rubro_insumo", "").strip()

    if not nombre or not rubro_insumo:
        flash("El nombre del proveedor y su rubro de insumos son obligatorios.", "danger")
        return redirect(url_for("index"))

    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)
    conn.execute("""
        UPDATE distribuidores
        SET nombre = ?, rut_empresa = ?, telefono = ?, rubro_insumo = ?
        WHERE id = ?
    """, (nombre, rut_empresa, telefono, rubro_insumo, distribuidor_id))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    flash(f"Proveedor '{nombre}' modificado correctamente.", "success")
    return redirect(url_for("index"))


@app.route("/distribuidor/eliminar/<int:distribuidor_id>", methods=["POST"])
def eliminar_distribuidor(distribuidor_id):
    """
    Permite eliminar un distribuidor y sus facturas asociadas.
    """
    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)
    conn.execute("DELETE FROM facturas WHERE distribuidor_id = ?", (distribuidor_id,))
    conn.execute("DELETE FROM distribuidores WHERE id = ?", (distribuidor_id,))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    flash("Distribuidor eliminado del registro.", "warning")
    return redirect(url_for("index"))


@app.route("/ganancia/nueva", methods=["POST"])
def nueva_ganancia():
    """
    Registra una ganancia diaria para Turno Mañana, Turno Tarde o Turno Completo (un solo bloque).
    Descuenta automáticamente los vales nulos del monto bruto para obtener el total final.
    """
    fecha = request.form.get("fecha", "").strip()
    tipo_turno = request.form.get("tipo_turno", "").strip()
    cajera = request.form.get("cajera", "").strip()
    monto_bruto_raw = request.form.get("monto_bruto", "0").strip()
    vales_nulos_raw = request.form.get("vales_nulos", "0").strip() or "0"
    observaciones = request.form.get("observaciones", "").strip()

    mes_redir = fecha[:7] if len(fecha) >= 7 else datetime.now().strftime("%Y-%m")

    if not (fecha and tipo_turno and cajera and monto_bruto_raw):
        flash("Por favor completa la fecha, el turno, el nombre de la cajera y el monto ingresado.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    if tipo_turno not in ("Mañana", "Tarde", "Completo"):
        flash("Tipo de turno inválido. Selecciona Turno Mañana, Turno Tarde o Turno Completo.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    try:
        datetime.strptime(fecha, "%Y-%m-%d")
    except ValueError:
        flash("La fecha ingresada no es válida.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    try:
        monto_bruto = int(float(monto_bruto_raw))
        vales_nulos = int(float(vales_nulos_raw))
        if monto_bruto <= 0:
            raise ValueError("monto")
        if vales_nulos < 0:
            raise ValueError("vales_neg")
    except ValueError:
        flash("El monto debe ser mayor a 0 y los vales nulos deben ser un número igual o mayor a 0.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    if vales_nulos > monto_bruto:
        flash("Los vales nulos no pueden ser mayores al monto total bruto ingresado.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    total_final = monto_bruto - vales_nulos

    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)

    es_valido, msg_error = validar_conflicto_turno(conn, fecha, tipo_turno)
    if not es_valido:
        conn.close()
        flash(msg_error, "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    conn.execute("""
        INSERT INTO ganancias_diarias (fecha, tipo_turno, cajera, monto_bruto, vales_nulos, total_final, observaciones)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (fecha, tipo_turno, cajera, monto_bruto, vales_nulos, total_final, observaciones))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    etiqueta_turno = f"Turno {tipo_turno}"
    flash(
        f"Ganancia de {etiqueta_turno} ({fecha} — Cajera: {cajera}) registrada: "
        f"Monto {formato_moneda(monto_bruto)} - Vales nulos {formato_moneda(vales_nulos)} = "
        f"Total final {formato_moneda(total_final)}.",
        "success"
    )
    return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))


@app.route("/ganancia/editar/<int:ganancia_id>", methods=["POST"])
def editar_ganancia(ganancia_id):
    """
    Permite modificar una ganancia diaria ya registrada, recalculando automáticamente el total final.
    """
    fecha = request.form.get("fecha", "").strip()
    tipo_turno = request.form.get("tipo_turno", "").strip()
    cajera = request.form.get("cajera", "").strip()
    monto_bruto_raw = request.form.get("monto_bruto", "0").strip()
    vales_nulos_raw = request.form.get("vales_nulos", "0").strip() or "0"
    observaciones = request.form.get("observaciones", "").strip()

    mes_redir = fecha[:7] if len(fecha) >= 7 else datetime.now().strftime("%Y-%m")

    if not (fecha and tipo_turno and cajera and monto_bruto_raw):
        flash("Todos los campos obligatorios de la ganancia diaria deben completarse.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    if tipo_turno not in ("Mañana", "Tarde", "Completo"):
        flash("Tipo de turno inválido.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    try:
        datetime.strptime(fecha, "%Y-%m-%d")
        monto_bruto = int(float(monto_bruto_raw))
        vales_nulos = int(float(vales_nulos_raw))
        if monto_bruto <= 0 or vales_nulos < 0:
            raise ValueError()
    except ValueError:
        flash("Verifica que la fecha, el monto (> 0) y los vales nulos (>= 0) sean válidos.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    if vales_nulos > monto_bruto:
        flash("Los vales nulos no pueden superar el monto bruto ingresado.", "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    total_final = monto_bruto - vales_nulos

    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)

    es_valido, msg_error = validar_conflicto_turno(conn, fecha, tipo_turno, excluir_id=ganancia_id)
    if not es_valido:
        conn.close()
        flash(msg_error, "danger")
        return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))

    conn.execute("""
        UPDATE ganancias_diarias
        SET fecha = ?, tipo_turno = ?, cajera = ?, monto_bruto = ?, vales_nulos = ?, total_final = ?, observaciones = ?
        WHERE id = ?
    """, (fecha, tipo_turno, cajera, monto_bruto, vales_nulos, total_final, observaciones, ganancia_id))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    flash(
        f"Registro de Turno {tipo_turno} ({fecha}) actualizado correctamente. Total final: {formato_moneda(total_final)}.",
        "success"
    )
    return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))


@app.route("/ganancia/eliminar/<int:ganancia_id>", methods=["POST"])
def eliminar_ganancia(ganancia_id):
    """
    Elimina un registro de ganancia diaria y vuelve al mes correspondiente.
    """
    conn = get_db_connection()
    restaurar_desde_formulario_si_necesario(conn)
    fila = conn.execute("SELECT fecha FROM ganancias_diarias WHERE id = ?", (ganancia_id,)).fetchone()
    mes_redir = fila["fecha"][:7] if fila and fila["fecha"] else datetime.now().strftime("%Y-%m")
    conn.execute("DELETE FROM ganancias_diarias WHERE id = ?", (ganancia_id,))
    actualizar_version_datos(conn)
    conn.commit()
    guardar_respaldo_nube(conn)
    conn.close()

    flash("Registro de ganancia diaria eliminado correctamente.", "warning")
    return redirect(url_for("index", mes=mes_redir, seccion="ganancias"))


# Filtro personalizado para formatear pesos chilenos / moneda de forma legible (ej: $245.000 o -$150.000)
@app.template_filter("moneda")
def formato_moneda(valor):
    try:
        num = int(valor)
        if num < 0:
            return "-${:,.0f}".format(abs(num)).replace(",", ".")
        return "${:,.0f}".format(num).replace(",", ".")
    except (ValueError, TypeError):
        return "$0"


# Inicializamos la base de datos automáticamente al arrancar la aplicación
# (Esto es fundamental cuando se despliega en servidores en la nube con Gunicorn como Render)
init_db()


if __name__ == "__main__":
    app.run(debug=True, port=5000)

