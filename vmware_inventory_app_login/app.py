#!/usr/bin/env python3
import os
import ssl
from datetime import datetime
from flask import Flask, request, render_template, send_file, redirect, url_for, flash, session
import pandas as pd

# VMware deps
try:
    from pyVim.connect import SmartConnect, Disconnect
    from pyVmomi import vim
    # SmartConnectNoSSL might be missing in some pyvmomi versions
    try:
        from pyVim.connect import SmartConnectNoSSL
    except ImportError:
        SmartConnectNoSSL = None
except Exception:
    SmartConnect = SmartConnectNoSSL = Disconnect = None
    vim = None

app = Flask(__name__)
# Usa una clave de sesión fuerte en producción (p. ej. desde variable de entorno)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "cambia-esta-clave")

# Config
MOCK_MODE = os.environ.get("MOCK", "0") == "1"

# -------------------- Helpers de sesión --------------------
def have_creds():
    return all(k in session for k in ("vc_host", "vc_user", "vc_pass"))

def clear_creds():
    for k in ("vc_host", "vc_user", "vc_pass", "vc_port", "vc_insecure"):
        session.pop(k, None)

# -------------------- Conexión --------------------
def connect_vsphere():
    if MOCK_MODE:
        return None
    if not have_creds():
        raise RuntimeError("No has iniciado sesión en vCenter.")
    host = session.get("vc_host")
    user = session.get("vc_user")
    pwd  = session.get("vc_pass")
    port = int(session.get("vc_port", 443))
    insecure = bool(int(session.get("vc_insecure", 1)))

    if insecure:
        if SmartConnectNoSSL is not None:
            si = SmartConnectNoSSL(host=host, user=user, pwd=pwd, port=port)
        else:
            # Fallback if SmartConnectNoSSL is missing: use SmartConnect with unverified context
            context = ssl._create_unverified_context()
            si = SmartConnect(host=host, user=user, pwd=pwd, port=port, sslContext=context)
    else:
        context = ssl.create_default_context()
        si = SmartConnect(host=host, user=user, pwd=pwd, port=port, sslContext=context)
    return si

def disconnect_vsphere(si):
    if si is not None and Disconnect is not None:
        try:
            Disconnect(si)
        except Exception:
            pass

# -------------------- Inventario --------------------
def get_inventory():
    if MOCK_MODE:
        # Datos de ejemplo
        return {
            "vms":[
                {"Name":"VM-App-01","PowerState":"poweredOn","NumCPU":4,"MemoryMB":8192,"GuestFullName":"Ubuntu","GuestHostname":"app01","IPs":"10.0.0.11","VMFolder":"Aplicaciones","Host":"esxi01","Datastores":"ds_nvme01","ToolsStatus":"toolsOk"},
                {"Name":"DB-Prod-01","PowerState":"poweredOn","NumCPU":8,"MemoryMB":16384,"GuestFullName":"Windows Server","GuestHostname":"dbprod01","IPs":"10.0.0.21;10.0.1.21","VMFolder":"Produccion","Host":"esxi02","Datastores":"ds_fc01","ToolsStatus":"toolsOk"},
                {"Name":"Test-WS","PowerState":"poweredOff","NumCPU":2,"MemoryMB":4096,"GuestFullName":"Windows 10","GuestHostname":"testws","IPs":"","VMFolder":"Testing","Host":"esxi01","Datastores":"ds_sata01","ToolsStatus":"toolsNotRunning"}
            ],
            "hosts":[
                {"Name":"esxi01","Model":"PowerEdge R650","CPUModel":"Intel Xeon Gold","CPUCores":48,"MemoryMB":393216,"ConnectionState":"connected","PowerState":"poweredOn","ProductFullName":"ESXi 8.0.2","Manufacturer":"Dell","BootTime":"2025-09-20 07:41:00"},
                {"Name":"esxi02","Model":"ProLiant DL380 Gen10","CPUModel":"Intel Xeon Gold","CPUCores":40,"MemoryMB":262144,"ConnectionState":"connected","PowerState":"poweredOn","ProductFullName":"ESXi 7.0.3","Manufacturer":"HPE","BootTime":"2025-10-05 03:17:00"}
            ],
            "datastores":[
                {"Name":"ds_nvme01","CapacityBytes":3*1024**4,"FreeBytes":1.2*1024**4,"Type":"VMFS","Url":"/vmfs/volumes/ds_nvme01"},
                {"Name":"ds_fc01","CapacityBytes":10*1024**4,"FreeBytes":7.3*1024**4,"Type":"VMFS","Url":"/vmfs/volumes/ds_fc01"},
                {"Name":"ds_sata01","CapacityBytes":2*1024**4,"FreeBytes":0.5*1024**4,"Type":"VMFS","Url":"/vmfs/volumes/ds_sata01"}
            ]
        }

    si = connect_vsphere()
    try:
        content = si.RetrieveContent()
        # VMs
        vm_rows = []
        cview = content.viewManager.CreateContainerView(content.rootFolder, [vim.VirtualMachine], True)
        for vm in cview.view:
            summary = vm.summary
            config = getattr(summary, "config", None)
            guest  = getattr(summary, "guest", None)
            runtime= getattr(summary, "runtime", None)

            # IPs
            ips = []
            try:
                for n in (guest.net or []):
                    if n.ipAddress:
                        if isinstance(n.ipAddress, list):
                            ips += n.ipAddress
                        else:
                            ips.append(n.ipAddress)
            except Exception:
                pass

            # Datastores
            ds_names = []
            try:
                for d in (vm.datastore or []):
                    name = getattr(getattr(d, "info", None), "name", None)
                    if name: ds_names.append(name)
            except Exception:
                pass

            name_val = getattr(config, "name", None) if config else None
            if hasattr(name_val, "strip"):
                name_val = name_val.strip()

            vm_rows.append({
                "Name": name_val or getattr(vm,"name",None),
                "PowerState": getattr(runtime, "powerState", None),
                "NumCPU": getattr(config, "numCpu", None),
                "MemoryMB": getattr(config, "memorySizeMB", None),
                "GuestFullName": getattr(config, "guestFullName", None) or getattr(guest, "guestFullName", None),
                "GuestHostname": getattr(guest, "hostName", None),
                "IPs": ";".join(sorted(set([ip for ip in ips if ip]))),
                "VMFolder": getattr(getattr(vm, "parent", None), "name", None),
                "Host": getattr(getattr(getattr(vm,"runtime",None),"host",None),"name", None),
                "Datastores": ";".join(ds_names),
                "ToolsStatus": getattr(guest, "toolsStatus", None),
            })
        cview.Destroy()

        # Hosts
        host_rows = []
        cview = content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True)
        for host in cview.view:
            hs = host.summary
            hardware = host.hardware
            runtime = host.runtime
            boot_time = getattr(runtime, "bootTime", None)
            host_rows.append({
                "Name": getattr(getattr(hs,"config",None),"name", None) or getattr(host,"name",None),
                "Model": getattr(getattr(hardware,"systemInfo",None),"model", None),
                "CPUModel": (hardware.cpuPkg[0].description if getattr(hardware,"cpuPkg",None) else None),
                "CPUCores": getattr(getattr(hardware,"cpuInfo",None),"numCpuThreads", None),
                "MemoryMB": getattr(hardware,"memorySize", None),
                "ConnectionState": getattr(runtime,"connectionState", None),
                "PowerState": getattr(runtime,"powerState", None),
                "ProductFullName": getattr(getattr(getattr(hs,"config",None),"product",None),"fullName", None),
                "Manufacturer": getattr(getattr(hardware,"systemInfo",None),"vendor", None),
                "BootTime": boot_time.isoformat(sep=' ') if boot_time else None,
            })
        cview.Destroy()

        # Datastores
        ds_rows = []
        cview = content.viewManager.CreateContainerView(content.rootFolder, [vim.Datastore], True)
        for ds in cview.view:
            info = ds.summary
            ds_rows.append({
                "Name": getattr(info, "name", getattr(ds, "name", None)),
                "CapacityBytes": getattr(info, "capacity", None),
                "FreeBytes": getattr(info, "freeSpace", None),
                "Type": getattr(info, "type", None),
                "Url": getattr(info, "url", None),
            })
        cview.Destroy()

        return {"vms": vm_rows, "hosts": host_rows, "datastores": ds_rows}
    finally:
        disconnect_vsphere(si)

def to_dataframe(items):
    df = pd.DataFrame(items)
    if not df.empty and df.columns.size > 0:
        df = df.sort_values(by=df.columns[0], na_position='last')
    return df

def export_excel(dfs_dict, filename_prefix="inventario_vmware"):
    output = pd.io.common.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for name, df in dfs_dict.items():
            sheet = name[:31] if name else "Sheet1"
            df.to_excel(writer, index=False, sheet_name=sheet)
    output.seek(0)
    return output, f"{filename_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"

# -------------------- Rutas --------------------
@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        host = request.form.get("host","").strip()
        user = request.form.get("user","").strip()
        pwd  = request.form.get("password","").strip()
        port = request.form.get("port","443").strip() or "443"
        insecure = "1" if request.form.get("insecure") == "on" else "0"

        if not host or not user or not pwd:
            flash("Completa host, usuario y contraseña.", "warning")
            return render_template("login.html", data=request.form)

        # guarda en sesión
        session["vc_host"] = host
        session["vc_user"] = user
        session["vc_pass"] = pwd
        session["vc_port"] = port
        session["vc_insecure"] = insecure

        # prueba conexión rápida (si pyvmomi disponible)
        if not MOCK_MODE and SmartConnect is None and SmartConnectNoSSL is None:
            flash("pyvmomi no está instalado. Instala dependencias para conexión real.", "warning")
            return redirect(url_for("index"))
        if not MOCK_MODE:
            try:
                si = connect_vsphere()
                disconnect_vsphere(si)
            except Exception as e:
                clear_creds()
                flash(f"No se pudo conectar: {e}", "danger")
                return render_template("login.html", data=request.form)

        flash("Sesión de vCenter iniciada.", "success")
        return redirect(url_for("index"))
    # GET
    return render_template("login.html", data={})

@app.route("/logout")
def logout():
    clear_creds()
    flash("Has cerrado la sesión de vCenter.", "info")
    return redirect(url_for("login"))

@app.route("/")
def index():
    stats = {"vm_total":0, "hosts_total":0, "ds_total":0}
    logged = have_creds()
    if not MOCK_MODE and not logged:
        return redirect(url_for("login"))
    try:
        inv = get_inventory()
        stats.update({
            "vm_total": len(inv["vms"]),
            "hosts_total": len(inv["hosts"]),
            "ds_total": len(inv["datastores"]),
        })
    except Exception as e:
        flash(str(e), "danger")
    return render_template("index.html", stats=stats, logged=logged)

@app.route("/vms")
def vms_view():
    if not MOCK_MODE and not have_creds():
        return redirect(url_for("login"))
    q = request.args.get("q", "").strip().lower()
    inv = get_inventory()
    rows = inv["vms"]
    if q:
        rows = [r for r in rows if q in str(r.get("Name","")).lower() or q in str(r.get("GuestHostname","")).lower()]
    df = to_dataframe(rows)
    return render_template("vms.html", rows=df.to_dict(orient="records"), q=q, count=len(rows))

@app.route("/hosts")
def hosts_view():
    if not MOCK_MODE and not have_creds():
        return redirect(url_for("login"))
    q = request.args.get("q", "").strip().lower()
    inv = get_inventory()
    rows = inv["hosts"]
    if q:
        rows = [r for r in rows if q in str(r.get("Name","")).lower() or q in str(r.get("Model","")).lower()]
    df = to_dataframe(rows)
    return render_template("hosts.html", rows=df.to_dict(orient="records"), q=q, count=len(rows))

@app.route("/datastores")
def datastores_view():
    if not MOCK_MODE and not have_creds():
        return redirect(url_for("login"))
    q = request.args.get("q", "").strip().lower()
    inv = get_inventory()
    rows = inv["datastores"]
    if q:
        rows = [r for r in rows if q in str(r.get("Name","")).lower() or q in str(r.get("Type","")).lower()]
    def fmt_bytes(b):
        try:
            return round(float(b)/(1024**3), 2)
        except Exception:
            return None
    for r in rows:
        r["CapacityGiB"] = fmt_bytes(r.get("CapacityBytes"))
        r["FreeGiB"] = fmt_bytes(r.get("FreeBytes"))
    df = to_dataframe(rows)
    return render_template("datastores.html", rows=df.to_dict(orient="records"), q=q, count=len(rows))

@app.route("/export/excel")
def export_all_excel():
    if not MOCK_MODE and not have_creds():
        return redirect(url_for("login"))
    inv = get_inventory()
    dfs = {k: to_dataframe(v) for k, v in inv.items()}
    bio, fname = export_excel(dfs, filename_prefix="inventario_vmware")
    return send_file(bio, as_attachment=True, download_name=fname, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

@app.route("/export/vms.xlsx")
def export_vms_excel():
    if not MOCK_MODE and not have_creds():
        return redirect(url_for("login"))
    inv = get_inventory()
    df = to_dataframe(inv["vms"])
    bio, fname = export_excel({"vms": df}, filename_prefix="vms")
    return send_file(bio, as_attachment=True, download_name=fname, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

@app.route("/export/hosts.xlsx")
def export_hosts_excel():
    if not MOCK_MODE and not have_creds():
        return redirect(url_for("login"))
    inv = get_inventory()
    df = to_dataframe(inv["hosts"])
    bio, fname = export_excel({"hosts": df}, filename_prefix="hosts")
    return send_file(bio, as_attachment=True, download_name=fname, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

@app.route("/export/datastores.xlsx")
def export_datastores_excel():
    if not MOCK_MODE and not have_creds():
        return redirect(url_for("login"))
    inv = get_inventory()
    df = to_dataframe(inv["datastores"])
    bio, fname = export_excel({"datastores": df}, filename_prefix="datastores")
    return send_file(bio, as_attachment=True, download_name=fname, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

if __name__ == "__main__":
    print("== Inventario VMware (con login) ==")
    print("Abre /login para ingresar host/usuario/clave. MOCK=1 para modo demo.")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=True)
