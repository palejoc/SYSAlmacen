# SYSAlmacen · Pimienta Kids

Almacén web en español para registrar productos con precio, stock local, SKU aleatorio único, talla, color, categoría interna y hasta ocho fotos. Guarda cada talla o color con stock propio como un producto simple. Puedes elegir la portada al editar. Las fotos se optimizan como JPG y se guardan en SQLite junto con el inventario.

**Enviar a WooCommerce** crea un borrador con precio regular, descripción, talla, color, stock inicial, portada y galería. Los envíos posteriores actualizan la misma ficha y conservan su estado de publicación. Marca **Enviar también el stock** cuando quieras reemplazar la cantidad remota con el stock local.

Los pedidos, ajustes y devoluciones hechos en WooCommerce se gestionan allí. Concilia las unidades locales con las ventas de la tienda antes de marcarlas para envío. Las categorías comerciales se asignan en WooCommerce.

## Primera instalación en Windows

Requiere Git y Python 3.10 a 3.14. `py -0p` muestra las instalaciones que conoce el lanzador. Para la tarea de inicio automático, usa una instalación de Python para todos los usuarios. Abre PowerShell en la carpeta donde guardas tus sistemas y clona el repositorio con la cuenta que tiene acceso. [Instaladores oficiales para Windows](https://www.python.org/downloads/windows/)

```powershell
git clone https://github.com/palejoc/SYSAlmacen.git
Set-Location SYSAlmacen
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Preparar.ps1
$almacenPython = '.\.venv\Scripts\python.exe'
& $almacenPython -m flask --app app crear-admin paul
& $almacenPython .\app.py
```

El comando pide la contraseña dos veces sin mostrarla. Abre [http://127.0.0.1:8002](http://127.0.0.1:8002) desde el servidor. Si el puerto 8002 está ocupado, configura `ALMACEN_PORT` en `.env` y usa ese valor en el proxy y en los chequeos. La instalación usa su propio entorno Python, configuración y base de datos.

Si el lanzador y el PATH no detectan el Python que ya usas en el servidor, pasa su ruta completa al instalador. Cambia la ruta del ejemplo por la de tu instalación.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Preparar.ps1 -PythonExe 'C:\Program Files\Python313\python.exe'
```

## Conectar la tienda

1. En **WooCommerce → Ajustes → Avanzado → REST API**, genera una clave con permiso **Lectura/Escritura** para una cuenta con permisos para administrar productos.
2. En el perfil de WordPress de una cuenta que pueda subir archivos, genera una **Contraseña de aplicación** llamada `SYSAlmacen`. Usa el nombre de inicio de sesión de esa cuenta. [Documentación de WordPress](https://developer.wordpress.org/advanced-administration/security/application-passwords/)
3. Abre `.env` con `notepad.exe .env` y completa los valores. Usa la URL HTTPS final de WordPress, con su subcarpeta de instalación si corresponde. Configura la moneda de la tienda y restringe el acceso de Windows al archivo `.env` y a la carpeta de datos a los administradores y a la cuenta de la app.

```dotenv
WOO_URL=https://tu-tienda.com
WOO_KEY=ck_...
WOO_SECRET=cs_...
WP_USER=usuario_wordpress
WP_APP_PASSWORD='xxxx xxxx xxxx xxxx xxxx xxxx'
WOO_NEW_STATUS=draft
ALMACEN_CURRENCY=PEN
```

```powershell
& $almacenPython -m flask --app app probar-woo
```

Reinicia el proceso después de guardar `.env`. Crea una ficha con dos fotos y pulsa **Enviar a WooCommerce**. Revisa el borrador, la moneda, el stock y el orden de la galería. Edita la ficha en SYSAlmacen y vuelve a enviarla para comprobar que mantiene el mismo ID. Después de revisar el borrador, publícalo en WordPress. Si deseas publicar los productos nuevos directamente, configura `WOO_NEW_STATUS=publish`.

SYSAlmacen envía los productos con la [API REST v3 de WooCommerce](https://woocommerce.github.io/woocommerce-rest-api-docs/#products) y sube las fotos con la [API de medios de WordPress](https://developer.wordpress.org/rest-api/reference/media/#create-a-media-item). Las conexiones salen desde el servidor del almacén por HTTPS.

## Producción junto a SYSFOOD y SYSCRM

Para entrar desde otras computadoras, agrega un subdominio al proxy HTTPS existente. El ejemplo usa `almacen.pimientakids.com`. Apunta el DNS al proxy, configura el certificado con tu método actual y dirige el tráfico a `127.0.0.1:8002`.

```dotenv
ALMACEN_TRUSTED_HOSTS=localhost,127.0.0.1,almacen.pimientakids.com
ALMACEN_HTTPS=1
ALMACEN_PORT=8002
```

Si usas Nginx, agrega este bloque dentro del virtual host **HTTPS** del almacén.

```nginx
client_max_body_size 65m;
location / {
    proxy_pass http://127.0.0.1:8002;
    proxy_set_header Host $host;
    proxy_read_timeout 360s;
}
```

Con `ALMACEN_HTTPS=1`, inicia sesión por el subdominio HTTPS. La consulta local de salud sigue disponible por HTTP. Cierra la ejecución manual con Ctrl+C y registra la tarea desde PowerShell como administrador.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Registrar-Tarea.ps1
Get-ScheduledTask -TaskName SYSAlmacen
Invoke-RestMethod http://127.0.0.1:8002/health
```

La tarea inicia la app al arrancar Windows con la cuenta `SYSTEM`. Si ya usas un gestor de servicios, registra el ejecutable `.venv\Scripts\python.exe` con la ruta absoluta a `app.py` y el directorio de trabajo del repositorio. Ejecuta una sola instancia de SYSAlmacen por base de datos.

## Actualizar desde GitHub

Para instalaciones con la tarea `SYSAlmacen`, desde la carpeta del repositorio y PowerShell como administrador:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Actualizar.ps1
Invoke-RestMethod http://127.0.0.1:8002/health
```

El script hace un respaldo, detiene la tarea, aplica `git pull --ff-only`, instala dependencias e inicia SYSAlmacen. Los respaldos quedan en la carpeta hermana `SYSAlmacen-respaldos`. Si administras el servicio por otro medio, respalda la base, detén ese proceso, ejecuta `git pull --ff-only` y `scripts\Preparar.ps1` y vuelve a arrancar el proceso.

Para crear un respaldo manual mientras SYSAlmacen funciona:

```powershell
$almacenPython = '.\.venv\Scripts\python.exe'
$almacenFecha = Get-Date -Format 'yyyyMMdd-HHmmss'
& $almacenPython -m flask --app app respaldo "..\SYSAlmacen-respaldos\almacen-$almacenFecha.sqlite3"
```

El respaldo contiene usuario, inventario y fotos. Respalda también `.env` por separado en un lugar restringido. Para recuperar un respaldo, detén SYSAlmacen y resguarda la carpeta de datos actual, incluidos los archivos `-wal` y `-shm` si existen. Crea una carpeta vacía, copia el respaldo allí como `almacen.sqlite3` y arranca la app con `ALMACEN_DATA_DIR` apuntando a esa carpeta.

## Si falla un envío

- En caso de error `401` o `403`, revisa las credenciales, sus permisos y que el servidor WordPress reciba el encabezado `Authorization`.
- Si recibes una redirección, usa la URL HTTPS definitiva. Las fichas quedan vinculadas a la URL de la tienda a la que se enviaron.
- Si el envío se interrumpe después de subir fotos, vuelve a pulsar **Enviar a WooCommerce**. SYSAlmacen recupera fotos ya subidas y busca el producto remoto por ID o por su SKU y referencia.
- Las fotos quitadas de una ficha salen de su galería en el siguiente envío. La biblioteca de WordPress conserva los archivos que ya existían.
