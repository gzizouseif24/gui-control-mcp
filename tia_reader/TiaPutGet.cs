// TiaPutGet: attach to the running TIA Portal that has a *_WORK_* project open, enable
// "Permit access with PUT/GET" on its CPU, report DB memory layouts, compile and save.
//
//   TiaPutGet.exe <part of the project path, must contain _WORK_>
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using Siemens.Engineering;
using Siemens.Engineering.Compiler;
using Siemens.Engineering.HW;
using Siemens.Engineering.HW.Features;
using Siemens.Engineering.SW;
using Siemens.Engineering.SW.Blocks;

static class TiaPutGet
{
    const string PublicApi = @"C:\Program Files\Siemens\Automation\Portal V18\PublicAPI\V18";

    static int Main(string[] args)
    {
        AppDomain.CurrentDomain.AssemblyResolve += (s, e) =>
        {
            string path = Path.Combine(PublicApi, new AssemblyName(e.Name).Name + ".dll");
            return File.Exists(path) ? Assembly.LoadFrom(path) : null;
        };
        if (args.Length != 1 || args[0].IndexOf("_WORK_", StringComparison.OrdinalIgnoreCase) < 0)
        {
            Console.Error.WriteLine("usage: TiaPutGet.exe <path part containing _WORK_>");
            return 2;
        }
        try { return Run(args[0]); }
        catch (Exception ex) { Console.Error.WriteLine("ERROR " + ex.GetType().Name + ": " + ex.Message); return 1; }
    }

    static void Log(string s) { Console.WriteLine(DateTime.Now.ToString("HH:mm:ss") + " " + s); }

    static int Run(string pathPart)
    {
        TiaPortalProcess proc = TiaPortal.GetProcesses().FirstOrDefault(p =>
            p.ProjectPath != null && p.ProjectPath.FullName.IndexOf(pathPart, StringComparison.OrdinalIgnoreCase) >= 0);
        if (proc == null) throw new Exception("no TIA Portal with a project matching " + pathPart);
        Log("attaching to TIA pid " + proc.Id + " (" + proc.ProjectPath.FullName + ")");
        using (TiaPortal tia = proc.Attach())
        {
            Project project = tia.Projects.First();
            foreach (Device d in project.Devices)
                foreach (DeviceItem item in AllItems(d.DeviceItems))
                {
                    var c = item.GetService<SoftwareContainer>();
                    if (c == null || !(c.Software is PlcSoftware)) continue;
                    var sw = (PlcSoftware)c.Software;
                    Log("CPU item " + item.Name + " on " + d.Name);
                    // find the PUT/GET attribute on the CPU item (name differs between versions)
                    bool set = false;
                    foreach (EngineeringAttributeInfo info in item.GetAttributeInfos())
                    {
                        string ln = info.Name.ToLowerInvariant(); if (ln.Contains("access") || ln.Contains("protect") || ln.Contains("put") || ln.Contains("connection") || ln.Contains("communication")) Log("  [attr] " + info.Name + " = " + SafeGet(item, info.Name)); if (info.Name.IndexOf("PutGet", StringComparison.OrdinalIgnoreCase) < 0 &&
                            info.Name.IndexOf("PUTGET", StringComparison.OrdinalIgnoreCase) < 0) continue;
                        object before = item.GetAttribute(info.Name);
                        Log("  attribute " + info.Name + " = " + before + " (" + info.AccessMode + ")");
                        if (before is bool && !(bool)before && info.AccessMode.ToString().Contains("Write"))
                        {
                            item.SetAttribute(info.Name, true);
                            Log("  -> set " + info.Name + " = " + item.GetAttribute(info.Name));
                            set = true;
                        }
                        else if (before is bool && (bool)before) set = true;
                    }
                    if (!set) Log("  no writable PUT/GET attribute found on this item");
                    foreach (PlcBlock b in sw.BlockGroup.Blocks)
                        if (b is DataBlock) Log("  " + b.Name + " MemoryLayout=" + b.GetAttribute("MemoryLayout"));
                    var r = sw.GetService<ICompilable>().Compile();
                    Log("  compile: " + r.State + " (" + r.ErrorCount + " errors, " + r.WarningCount + " warnings)");
                }
            project.Save();
            Log("saved");
        }
        return 0;
    }

    static object SafeGet(DeviceItem i, string n) { try { return i.GetAttribute(n); } catch (Exception e) { return "<" + e.GetType().Name + ">"; } }

    static IEnumerable<DeviceItem> AllItems(DeviceItemComposition items)
    {
        foreach (DeviceItem i in items)
        {
            yield return i;
            foreach (DeviceItem c in AllItems(i.DeviceItems)) yield return c;
        }
    }
}
