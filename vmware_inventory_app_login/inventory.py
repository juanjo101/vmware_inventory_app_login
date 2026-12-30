"""Read one inventory using a dedicated SDK stub. No persistent VMware session."""
import re
import ssl
from contextlib import contextmanager
from datetime import datetime, timezone
from io import BytesIO
from ipaddress import IPv4Address

from xlsxwriter import Workbook
from pyVmomi import SoapStubAdapter, vim


def configure_target(env):
    # Only administrator-supplied IPv4 literals or strict DNS names; HTTPS/443 only.
    host = env.get("VC_HOST", "").lower()
    try:
        ip = IPv4Address(host)
    except ValueError:
        if (not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
                or host.endswith((".localhost", ".localdomain"))):
            raise ValueError("VC_HOST must be an approved FQDN or IPv4 address") from None
    else:
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.packed[0] == 0:
            raise ValueError("Invalid VC_HOST")
    context = ssl.create_default_context(cafile=env.get("VC_CA_FILE") or None)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return host, context


def fetch(target, user, password):
    host, context = target
    stub = SoapStubAdapter(host=host, port=443, sslContext=context,
                           version="vim.version.version11", httpConnectionTimeout=10)
    try:
        content = vim.ServiceInstance("ServiceInstance", stub).RetrieveContent()
        manager = content.sessionManager
        manager.Login(user, password, None)
        try:
            return collect(content)
        finally:
            manager.Logout()
    finally:
        stub.DropConnections()


@contextmanager
def view(content, kind):
    container = content.viewManager.CreateContainerView(content.rootFolder, [kind], True)
    try:
        objects = container.view
        if len(objects) > 5000:
            raise ValueError('Inventory too large')
        yield objects
    finally:
        container.Destroy()


def export_excel(inventory, prefix):
    output = BytesIO()
    with Workbook(output, {"in_memory": True, "strings_to_formulas": False,
                           "strings_to_urls": False}) as book:
        for name, rows in inventory.items():
            sheet = book.add_worksheet(name)
            if not rows:
                continue
            columns = list(rows[0])
            sheet.write_row(0, 0, columns)
            for number, row in enumerate(rows, 1):
                for col, key in enumerate(columns):
                    value = row[key]
                    if isinstance(value, str):
                        sheet.write_string(number, col, value)
                    else:
                        sheet.write(number, col, value)
    output.seek(0)
    return output, f"{prefix}_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}.xlsx"



def demo():
    return {
        "vms":[
            {"Name":"VM-App-01","PowerState":"poweredOn","NumCPU":4,"MemoryMB":8192,"GuestFullName":"Ubuntu","GuestHostname":"app01","IPs":"192.0.2.11","VMFolder":"Aplicaciones","Host":"esxi01","Datastores":"ds_nvme01","ToolsStatus":"toolsOk"},
            {"Name":"Demo-DB-01","PowerState":"poweredOn","NumCPU":8,"MemoryMB":16384,"GuestFullName":"Windows Server","GuestHostname":"demo-db","IPs":"192.0.2.21;198.51.100.21","VMFolder":"Demo","Host":"esxi02","Datastores":"ds_fc01","ToolsStatus":"toolsOk"},
            {"Name":"Test-WS","PowerState":"poweredOff","NumCPU":2,"MemoryMB":4096,"GuestFullName":"Windows 10","GuestHostname":"testws","IPs":"","VMFolder":"Testing","Host":"esxi01","Datastores":"ds_sata01","ToolsStatus":"toolsNotRunning"}
        ],
        "hosts":[
            {"Name":"esxi01","Model":"PowerEdge R650","CPUModel":"Intel Xeon Gold","CPUCores":48,"MemoryMB":393216,"ConnectionState":"connected","PowerState":"poweredOn","ProductFullName":"ESXi 8.0.2","Manufacturer":"Dell","BootTime":"2025-09-20 07:41:00"},
            {"Name":"esxi02","Model":"ProLiant DL380 Gen10","CPUModel":"Intel Xeon Gold","CPUCores":40,"MemoryMB":262144,"ConnectionState":"connected","PowerState":"poweredOn","ProductFullName":"ESXi 7.0.3","Manufacturer":"HPE","BootTime":"2025-10-05 03:17:00"}
        ],
        "datastores":[
            {"Name":"ds_nvme01","CapacityBytes":3*1024**4,"FreeBytes":1.2*1024**4,"Type":"VMFS"},
            {"Name":"ds_fc01","CapacityBytes":10*1024**4,"FreeBytes":7.3*1024**4,"Type":"VMFS"},
            {"Name":"ds_sata01","CapacityBytes":2*1024**4,"FreeBytes":0.5*1024**4,"Type":"VMFS"}
        ]
    }


def collect(content):
    # VMs
    vm_rows = []
    with view(content, vim.VirtualMachine) as objects:
        for vm in objects:
            summary = vm.summary
            config = getattr(summary, "config", None)
            guest  = getattr(summary, "guest", None)
            runtime= getattr(summary, "runtime", None)

            ips = [ip for nic in (getattr(getattr(vm, "guest", None), "net", None) or [])
                   for ip in (nic.ipAddress or []) if ip]
            ds_names = [d.name for d in (vm.datastore or []) if d.name]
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
                "IPs": ";".join(sorted(set(ips))),
                "VMFolder": getattr(getattr(vm, "parent", None), "name", None),
                "Host": getattr(getattr(getattr(vm,"runtime",None),"host",None),"name", None),
                "Datastores": ";".join(ds_names),
                "ToolsStatus": getattr(guest, "toolsStatus", None),
            })

    # Hosts
    host_rows = []
    with view(content, vim.HostSystem) as objects:
        for host in objects:
            hs = host.summary
            hardware = host.hardware
            runtime = host.runtime
            boot_time = getattr(runtime, "bootTime", None)
            host_rows.append({
                "Name": getattr(getattr(hs,"config",None),"name", None) or getattr(host,"name",None),
                "Model": getattr(getattr(hardware,"systemInfo",None),"model", None),
                "CPUModel": (hardware.cpuPkg[0].description if getattr(hardware,"cpuPkg",None) else None),
                "CPUCores": getattr(getattr(hardware,"cpuInfo",None),"numCpuCores", None),
                "MemoryMB": (hardware.memorySize // 1024**2 if hardware else None),
                "ConnectionState": getattr(runtime,"connectionState", None),
                "PowerState": getattr(runtime,"powerState", None),
                "ProductFullName": getattr(getattr(getattr(hs,"config",None),"product",None),"fullName", None),
                "Manufacturer": getattr(getattr(hardware,"systemInfo",None),"vendor", None),
                "BootTime": boot_time.isoformat(sep=' ') if boot_time else None,
            })

    # Datastores
    ds_rows = []
    with view(content, vim.Datastore) as objects:
        for ds in objects:
            info = ds.summary
            ds_rows.append({
                "Name": getattr(info, "name", getattr(ds, "name", None)),
                "CapacityBytes": getattr(info, "capacity", None),
                "FreeBytes": getattr(info, "freeSpace", None),
                "Type": getattr(info, "type", None),
            })

    return {"vms": vm_rows, "hosts": host_rows, "datastores": ds_rows}
