# 🥐 Panadería San Michell — Sistema de Control de Distribuidores, Facturas y Gastos

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/deborafernandas/panaderia-san-michell)

Aplicación web comercial desarrollada con **Python (Flask)**, **SQLite** y **Chart.js** para administrar los proveedores/distribuidores, pedidos e ingreso de facturas de la **Panadería San Michell**.

## ✨ Funcionalidades Principales

1. **Gestión de Distribuidores:**
   - Registro de distribuidores con nombre de empresa, RUT/ID, teléfono y rubro/insumos que provee (ej. Harinas, Lácteos, Repostería).
2. **Ingreso de Facturas por Pestañas (Diarias, Semanales y Mensuales):**
   - Clasificación manual mediante pestañas interactivas según si la factura corresponde a un gasto **Diario**, **Semanal** o **Mensual**.
   - Registro de **Número de Factura**, **Fecha de emisión**, **Detalle del pedido**, **Monto a cancelar** y **Medio de pago** (`Efectivo`, `Cheque` o `Transferencia`).
3. **Ganancias Diarias por Turno y Cajera:**
   - Registro día por día y mes a mes con soporte para **Turno Mañana**, **Turno Tarde** o **Turno Completo** (un solo bloque cuando la misma cajera cubre mañana y tarde).
   - Descuento automático de **Vales Nulos** (`Total Final = Monto Bruto - Vales Nulos`) con validación instantánea, edición y resumen acumulado por cajera y por turno.
4. **Resumen Mensual Completo y Balance Financiero (Ganancias − Gastos de Facturas):**
   - Resta automáticamente los gastos totales de las facturas ingresadas en el mes a las ganancias netas acumuladas.
   - Presenta gráficos interactivos (Chart.js) y un informe imprimible/exportable a PDF con el balance neto, desglose por turno, por cajera, detalle día por día y listado de facturas por proveedor.

## ☁️ Despliegue Gratis 24/7 en Render

Este repositorio ya incluye configuración automática (`render.yaml` y `gunicorn`). Para publicarlo permanentemente en la nube gratis:
1. Haz clic en el botón morado **Deploy to Render** de arriba (o entra a [dashboard.render.com/blueprint/new](https://dashboard.render.com/blueprint/new)).
2. Inicia sesión con tu cuenta de GitHub (`deborafernandas`).
3. Selecciona el repositorio `panaderia-san-michell` y presiona **Apply**.

## 🚀 Cómo ejecutar el proyecto en tu computador

1. **Instalar dependencias:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Iniciar el servidor de Flask:**
   ```bash
   python app.py
   ```

3. **Abrir en el navegador:**
   Ingresa a `http://127.0.0.1:5000`
