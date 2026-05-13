# Inventario VMware (Flask + Login vCenter)
- Pide host, usuario y contraseña en `/login` y los guarda en **sesión** (no en disco).
- Vistas: `/`, `/vms`, `/hosts`, `/datastores`
- Exportación: `/export/*.xlsx`
- Demo sin vCenter: `MOCK=1`

## Uso
```bash
pip install -r requirements.txt
python app.py
# Abre http://localhost:5000/login
```
**Producción**: establece `FLASK_SECRET_KEY` con una clave fuerte.
