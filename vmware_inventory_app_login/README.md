# Inventario VMware de solo lectura

Aplicación privada. Si necesitas una ficha pública, enlaza a documentación o a una
instancia detrás de un control de acceso; no publiques el formulario de VMware
ni expongas el puerto de Waitress. No se admite incrustación en marcos.

## Demo local (PowerShell, Python 3.12)

Desde la raíz del repositorio, sin activar otro Python:

~~~powershell
python -m venv .venv
cd vmware_inventory_app_login
..\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt
..\.venv\Scripts\python.exe -m pip check
..\.venv\Scripts\python.exe -m unittest -v
$env:MOCK='1'
..\.venv\Scripts\python.exe app.py
~~~

Abre http://127.0.0.1:5000/login y pulsa «Entrar a la demo». Prueba las
tres tablas, su filtro local, las cuatro descargas y Salir. Detén con Ctrl+C
y elimina la variable MOCK antes de cambiar de modo. En Linux usa
../.venv/bin/python y MOCK=1 ../.venv/bin/python app.py. Solo en la demo
se permite HTTP, exclusivamente en loopback con cookie distinta, clave
aleatoria por arranque, sin campos de credenciales ni conexión VMware.
No reenvíes el puerto de la demo mediante proxies.

## Configuración privada

Usa **python app.py** (Waitress, un proceso con hilos, sin depurador).
No uses flask run, recargadores, varios workers ni réplicas. Sin MOCK=1 la
aplicación rechaza configuración incompleta; no cambia a demo por fallo.

| Variable | Política |
| --- | --- |
| MOCK | 0 por defecto. 1 solo en desarrollo. |
| FLASK_SECRET_KEY | Obligatoria fuera de demo. Genera 32 bytes aleatorios por despliegue (secrets.token_hex(32), 64 caracteres hexadecimales). Inyecta desde gestor de secretos; nunca por argumentos, repositorio o imagen. No reutilices una clave anterior. |
| APP_HOST | Nombre DNS exacto del sitio sin puerto, por ejemplo inventario.example.invalid. HTTPS público del proxy en 443. |
| VC_HOST | Único destino aprobado, FQDN o IPv4, sin esquema, ruta o puerto. SOAP /sdk HTTPS 443, versión API 6.5, timeout de socket 10 s, no plazo global. |
| VC_CA_FILE | Opcional: ruta local a bundle PEM legible de CA aprobadas, sustituye las raíces del sistema; sin ella se usa la confianza predeterminada. TLS 1.2 mínimo, certificado y nombre obligatorios. No existe modo inseguro. |
| PROXY_IP | IPv4 del único proxy inmediato de confianza; por defecto 127.0.0.1. Solo se confía en X-Forwarded-Proto de ese origen. |
| PORT / BIND_ALL | 5000 / 0. Escucha en 127.0.0.1; 1 habilita todas las interfaces solo en modo privado aislado. |

- El proxy debe autenticar a los operadores (SSO/MFA), sobrescribir Host con
  APP_HOST y X-Forwarded-Proto con https, descartar cabeceras reenviadas del
  cliente y rechazar tráfico sin TLS. Aísla el backend por firewall y usa
  loopback o transporte protegido hasta Waitress. No registres cuerpos, cookies,
  consultas o cabeceras sensibles ni actives trazas, cachés o captura de sesiones.
  Aplica límites por origen y usuario en el proxy; el tope global de 10 intentos
  reales por minuto es solo un respaldo y puede provocar denegación de servicio.
- Restringe DNS y salida a la IP aprobada de VMware:443 mediante política de red.
  La validación del nombre configurado no garantiza a qué IP resolverá.
  Usa cuentas individuales de solo lectura con ámbito limitado. Quien inicia
  sesión puede ver y descargar todo lo que VMware devuelva a su cuenta.
- Docker: desde este directorio ejecuta docker build -t inventory-local .
  Usa una red privada solo para proxy y backend, sin publicar puertos; configura
  BIND_ALL=1 y PROXY_IP de esa red, monta la CA de solo lectura y aplica límites
  de memoria y CPU. La imagen se ejecuta como UID 10001. No incluye las pruebas.
- Al migrar, detén la versión anterior, invalida sus claves y sesiones, elimina
  sus cookies desde el navegador/proxy y rota las credenciales usadas allí si
  pudieron quedar expuestas. Revisa también retención de registros y copias.

## Flujo y límites

El servidor recibe usuario y contraseña solo en el POST de acceso. Consulta una
vez con un adaptador propio, intenta Logout incluso si la lectura falla y cierra
las conexiones. Si falla el cierre remoto, no emite sesión local; configura
también caducidad remota. No se garantiza borrado físico de RAM ni de volcados.
El servidor conserva solo el inventario, el token CSRF y el plazo de vida por
identificador. No hay base de datos, sesión VMware compartida ni renovación
automática. Los datos ya descargados no se pueden revocar.

Cookie firmada __Host-inventory con identificador opaco, Secure, HttpOnly,
SameSite=Strict y Path=/. Sesión previa de 5 min, de un solo uso para login;
se reemplaza al autenticar. Instantánea de 10 min absolutos desde el acceso.
La expiración se comprueba en cada petición y un hilo purga cada 15 s. Salir
(POST con CSRF) y reiniciar invalidan las sesiones correspondientes. Una cookie
activa robada sigue siendo de portador hasta revocación; una respuesta ya
iniciada puede terminar. Los cambios de permisos en VMware no se reflejan
hasta la siguiente lectura: cierra la sesión y vuelve a entrar para actualizar.
Para revocar todo de inmediato, reinicia el proceso.

Máximo 256 sesiones previas, 32 autenticadas, 5000 objetos por categoría y
2 MiB de JSON por instantánea tras obtenerla. Cuerpo máximo 8 KiB. Las tablas
y XLSX omiten la URL del datastore. Las cadenas se escriben como texto, no como
fórmulas o enlaces. Las direcciones y nombres restantes son sensibles: protege
los archivos descargados. El filtro funciona en el navegador sin parámetros
de consulta; no limita la exportación. Los recursos web son locales.

## Verificación reproducible

Ejecuta los comandos de la demo sin necesidad de configurar VMware. Las pruebas
HTTP arrancan procesos temporales en loopback; el modo no demo solo recibe GET
con nombres reservados. El resto usa el cliente Flask, dobles del SDK o un
transporte simulado. No hace falta ninguna credencial. Para auditar desde este
directorio, en un entorno de herramientas aparte:

~~~sh
python -m venv .audit
.audit/bin/python -m pip install pip-audit==2.10.1
.audit/bin/python -m pip_audit --disable-pip --no-deps -r requirements.txt
~~~

En Windows usa .audit\Scripts\python.exe. Se revisan los paquetes enumerados
(incluidas dependencias transitivas fijadas); comprueba también pip check en
un entorno limpio. El análisis de avisos conocidos no cubre la imagen base ni
garantiza integridad de artefactos. Revisa actualizaciones y hashes antes del
despliegue. CI propuesta: Windows y Linux, Python 3.12 y 3.13.

| Pruebas en test_security.py | Resultado esperado |
| --- | --- |
| EntryPoint | python app.py, demo HTTP, login, navegación, descargas y logout; GET con proxy autorizado y rechazo sin HTTPS |
| Units | Rechazo de configuración insegura, límites y purga; certificado rechazado sin reintento, limpieza de vistas y conexión; XLSX literal |
| Web: acceso y sesión | GET/HEAD protegidos, CSRF, rotación, cookies, replay tras logout, expiración sin renovación y aislamiento entre clientes |
| Web: entradas y errores | Rechazo de host, puerto, TLS opcional, claves duplicadas, cuerpos grandes y HTTP; mensajes genéricos y límites |
| Web: contenido | Escape HTML, cabeceras, cuatro libros válidos, demo sin credenciales |

Antes de desplegar valida por separado el proxy y los certificados reales,
el alcance de permisos y compatibilidad de la API, los límites de capacidad y
la presentación en los navegadores de destino. No uses datos reales en CI.
