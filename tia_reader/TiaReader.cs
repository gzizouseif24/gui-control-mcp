// TiaReader: read-only TIA Portal V18 Openness exporter for the GUI-Control MCP.
//
//   TiaReader.exe <project.ap18> <out dir>
//
// Opens the project WITHOUT user interface, never saves, compiles, downloads or goes
// online. Writes <out dir>\index.json (PLCs, IP addresses, blocks with type/number/
// language/memory layout, PLC data types) and exports every DB and UDT as SimaticML
// XML (<out dir>\xml\*.xml) for gui_mcp/tia_model.py to parse.
//
// Requires the Windows user to be in the "Siemens TIA Openness" group (fresh sign-in).
// Build: tia_reader\build.ps1 (C# 5 via the .NET Framework csc.exe, x64).
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Web.Script.Serialization;
using Siemens.Engineering;
using Siemens.Engineering.HW;
using Siemens.Engineering.HW.Features;
using Siemens.Engineering.SW;
using Siemens.Engineering.SW.Blocks;
using Siemens.Engineering.SW.Types;

static class TiaReader
{
    const string PublicApi = @"C:\Program Files\Siemens\Automation\Portal V18\PublicAPI\V18";

    static int Main(string[] args)
    {
        // Siemens.Engineering*.dll are not copied next to the exe: load them from the TIA install.
        AppDomain.CurrentDomain.AssemblyResolve += (s, e) =>
        {
            string name = new AssemblyName(e.Name).Name;
            string path = Path.Combine(PublicApi, name + ".dll");
            return File.Exists(path) ? Assembly.LoadFrom(path) : null;
        };
        if (args.Length != 2)
        {
            Console.Error.WriteLine("usage: TiaReader.exe <project.ap18> <out dir>");
            return 2;
        }
        try
        {
            return Run(new FileInfo(args[0]), new DirectoryInfo(args[1]));
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("ERROR " + ex.GetType().Name + ": " + ex.Message);
            return 1;
        }
    }

    static int Run(FileInfo projectFile, DirectoryInfo outDir)
    {
        var xmlDir = new DirectoryInfo(Path.Combine(outDir.FullName, "xml"));
        if (xmlDir.Exists) xmlDir.Delete(true);   // our own previous export only
        xmlDir.Create();

        var plcs = new List<object>();
        using (var tia = new TiaPortal(TiaPortalMode.WithoutUserInterface))
        {
            Console.Error.WriteLine("Opening " + projectFile.FullName + " (no user interface)...");
            Project project = tia.Projects.Open(projectFile);
            try
            {
                foreach (Device device in AllDevices(project))
                    foreach (DeviceItem item in AllItems(device.DeviceItems))
                    {
                        var container = item.GetService<SoftwareContainer>();
                        if (container == null) continue;
                        var sw = container.Software as PlcSoftware;
                        if (sw == null) continue;
                        Console.Error.WriteLine("PLC " + sw.Name + " on device " + device.Name);
                        plcs.Add(ReadPlc(device, sw, xmlDir));
                    }
            }
            finally
            {
                project.Close();   // read-only: nothing was changed, nothing is saved
            }
        }
        var index = new Dictionary<string, object> {
            { "project", projectFile.FullName }, { "read_at", DateTime.Now.ToString("s") }, { "plcs", plcs } };
        var json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.Serialize(index);
        File.WriteAllText(Path.Combine(outDir.FullName, "index.json"), json);
        Console.Error.WriteLine("Wrote " + Path.Combine(outDir.FullName, "index.json"));
        return 0;
    }

    static Dictionary<string, object> ReadPlc(Device device, PlcSoftware sw, DirectoryInfo xmlDir)
    {
        var blocks = new List<object>();
        foreach (PlcBlock b in AllBlocks(sw.BlockGroup))
        {
            var row = new Dictionary<string, object> {
                { "name", b.Name }, { "kind", b.GetType().Name }, { "number", b.Number },
                { "language", b.ProgrammingLanguage.ToString() }, { "consistent", b.IsConsistent } };
            try { row["optimized"] = b.MemoryLayout == MemoryLayout.Optimized; }
            catch (Exception) { row["optimized"] = null; }
            if (b is DataBlock)
                row["xml"] = Export(b, xmlDir, "DB_" + b.Name, row);
            blocks.Add(row);
        }
        var types = new List<object>();
        foreach (PlcType t in AllTypes(sw.TypeGroup))
        {
            var row = new Dictionary<string, object> { { "name", t.Name }, { "consistent", t.IsConsistent } };
            row["xml"] = Export(t, xmlDir, "UDT_" + t.Name, row);
            types.Add(row);
        }
        return new Dictionary<string, object> {
            { "name", sw.Name }, { "device", device.Name }, { "addresses", Addresses(device) },
            { "blocks", blocks }, { "udts", types } };
    }

    // Export to SimaticML. Inconsistent (uncompiled) objects cannot be exported: recorded, not fatal.
    static string Export(IEngineeringObject obj, DirectoryInfo xmlDir, string fileName, Dictionary<string, object> row)
    {
        string safe = string.Concat(fileName.Select(c => Path.GetInvalidFileNameChars().Contains(c) ? '_' : c));
        var file = new FileInfo(Path.Combine(xmlDir.FullName, safe + ".xml"));
        try
        {
            var method = obj.GetType().GetMethod("Export", new[] { typeof(FileInfo), typeof(ExportOptions) });
            method.Invoke(obj, new object[] { file, ExportOptions.WithDefaults });
            return file.FullName;
        }
        catch (Exception ex)
        {
            var inner = ex is TargetInvocationException && ex.InnerException != null ? ex.InnerException : ex;
            row["export_error"] = inner.Message;
            return null;
        }
    }

    static List<string> Addresses(Device device)
    {
        var result = new List<string>();
        foreach (DeviceItem item in AllItems(device.DeviceItems))
        {
            var ni = item.GetService<NetworkInterface>();
            if (ni == null) continue;
            foreach (Node node in ni.Nodes)
            {
                try
                {
                    object addr = node.GetAttribute("Address");
                    if (addr != null && addr.ToString().Length > 0) result.Add(addr.ToString());
                }
                catch (Exception) { }
            }
        }
        return result;
    }

    static IEnumerable<Device> AllDevices(Project project)
    {
        foreach (Device d in project.Devices) yield return d;
        foreach (DeviceUserGroup g in project.DeviceGroups)
            foreach (Device d in GroupDevices(g)) yield return d;
    }

    static IEnumerable<Device> GroupDevices(DeviceUserGroup group)
    {
        foreach (Device d in group.Devices) yield return d;
        foreach (DeviceUserGroup g in group.Groups)
            foreach (Device d in GroupDevices(g)) yield return d;
    }

    static IEnumerable<DeviceItem> AllItems(DeviceItemComposition items)
    {
        foreach (DeviceItem i in items)
        {
            yield return i;
            foreach (DeviceItem c in AllItems(i.DeviceItems)) yield return c;
        }
    }

    static IEnumerable<PlcBlock> AllBlocks(PlcBlockGroup group)
    {
        foreach (PlcBlock b in group.Blocks) yield return b;
        foreach (PlcBlockGroup g in group.Groups)
            foreach (PlcBlock b in AllBlocks(g)) yield return b;
    }

    static IEnumerable<PlcType> AllTypes(PlcTypeGroup group)
    {
        foreach (PlcType t in group.Types) yield return t;
        foreach (PlcTypeGroup g in group.Groups)
            foreach (PlcType t in AllTypes(g)) yield return t;
    }
}
