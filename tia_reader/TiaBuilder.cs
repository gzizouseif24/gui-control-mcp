// TiaBuilder: turn a WORK copy of an S7-1200 project into an S7-1500 test twin, for PLCSIM
// (PLCSIM V18 simulates S7-1200 only over Softbus; WinCC Classic needs TCP/IP = S7-1500).
//
//   TiaBuilder.exe <project.ap18> <ip address>
//
// Refuses any project path without "_WORK_". Steps: compile + export the 1200's PLC data
// types, tag tables and blocks (SimaticML) -> delete the 1200 device -> create a CPU 1511
// with the same PROFINET address -> import everything -> compile -> save.
// Standard-access DBs keep their layout, so WinCC's absolute addresses stay valid.
// Build: tia_reader\build.ps1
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
using Siemens.Engineering.SW.Tags;
using Siemens.Engineering.SW.Types;

static class TiaBuilder
{
    const string PublicApi = @"C:\Program Files\Siemens\Automation\Portal V18\PublicAPI\V18";
    static readonly string[] Cpu1500 = {
        "OrderNumber:6ES7 511-1AK02-0AB0/V2.9", "OrderNumber:6ES7 511-1AK02-0AB0/V3.0",
        "OrderNumber:6ES7 511-1AK02-0AB0/V2.8" };

    static int Main(string[] args)
    {
        AppDomain.CurrentDomain.AssemblyResolve += (s, e) =>
        {
            string path = Path.Combine(PublicApi, new AssemblyName(e.Name).Name + ".dll");
            return File.Exists(path) ? Assembly.LoadFrom(path) : null;
        };
        if (args.Length != 2)
        {
            Console.Error.WriteLine("usage: TiaBuilder.exe <project.ap18> <ip address>");
            return 2;
        }
        if (args[0].IndexOf("_WORK_", StringComparison.OrdinalIgnoreCase) < 0)
        {
            Console.Error.WriteLine("REFUSED: only projects inside a *_WORK_* folder may be modified: " + args[0]);
            return 3;
        }
        try { return Run(new FileInfo(args[0]), args[1]); }
        catch (Exception ex)
        {
            Console.Error.WriteLine("ERROR " + ex.GetType().Name + ": " + ex.Message);
            return 1;
        }
    }

    static void Log(string s) { Console.WriteLine(DateTime.Now.ToString("HH:mm:ss") + " " + s); }

    static int Run(FileInfo projectFile, string ip)
    {
        var tmp = new DirectoryInfo(Path.Combine(Path.GetTempPath(), "tiabuilder_" + DateTime.Now.Ticks));
        tmp.Create();
        using (var tia = new TiaPortal(TiaPortalMode.WithoutUserInterface))
        {
            Log("opening " + projectFile.FullName);
            Project project = tia.Projects.Open(projectFile);
            try
            {
                Device srcDevice; PlcSoftware src;
                FindPlc(project, out srcDevice, out src);
                Log("source PLC " + src.Name + " on device " + srcDevice.Name);
                Report("compile source", src.GetService<ICompilable>().Compile());

                // ---- export
                var types = ExportAll(AllTypes(src.TypeGroup), tmp, "type");
                var tables = ExportAll(AllTagTables(src.TagTableGroup), tmp, "tags");
                var blocks = AllBlocks(src.BlockGroup).ToList();
                var plain = ExportAll(blocks.Where(b => !(b is InstanceDB)).Cast<IEngineeringObject>(), tmp, "block");
                var inst = ExportAll(blocks.Where(b => b is InstanceDB).Cast<IEngineeringObject>(), tmp, "idb");
                Log(string.Format("exported {0} types, {1} tag tables, {2} blocks + {3} instance DBs to {4}",
                    types.Count, tables.Count, plain.Count, inst.Count, tmp.FullName));

                // ---- replace the CPU
                string devName = srcDevice.Name.Replace("1200", "1500");
                if (devName == srcDevice.Name) devName += "_1500";
                srcDevice.Delete();
                Log("deleted " + devName.Replace("1500", "1200"));
                Device dev = null;
                foreach (string typeId in Cpu1500)
                {
                    try { dev = project.Devices.CreateWithItem(typeId, "PLC_1", devName); Log("created " + devName + " (" + typeId + ")"); break; }
                    catch (Exception ex) { Log("  " + typeId + " not available: " + ex.Message); }
                }
                if (dev == null) throw new Exception("no CPU 1511 type available in this TIA installation");
                Device dummy; PlcSoftware dst;
                FindPlc(project, out dummy, out dst, dev);
                SetAddress(project, dev, ip);

                // ---- import (types and tags first, instance DBs after their FBs)
                foreach (var f in types) dst.TypeGroup.Types.Import(f, ImportOptions.Override);
                foreach (var f in tables) dst.TagTableGroup.TagTables.Import(f, ImportOptions.Override);
                foreach (var f in plain) dst.BlockGroup.Blocks.Import(f, ImportOptions.Override);
                foreach (var f in inst) dst.BlockGroup.Blocks.Import(f, ImportOptions.Override);
                Log("imported into " + dst.Name);

                var result = dst.GetService<ICompilable>().Compile();
                Report("compile S7-1500", result);
                project.Save();
                Log("saved " + projectFile.FullName);
                return result.ErrorCount == 0 ? 0 : 4;
            }
            finally { project.Close(); }
        }
    }

    static void FindPlc(Project project, out Device device, out PlcSoftware sw, Device only = null)
    {
        // Openness hands out a new wrapper per lookup, so `d == only` is never true: search the
        // given device itself instead of comparing references.
        IEnumerable<Device> devices = only != null ? new[] { only }
            : project.Devices.Concat(project.DeviceGroups.SelectMany(g => g.Devices));
        foreach (Device d in devices)
        {
            foreach (DeviceItem item in AllItems(d.DeviceItems))
            {
                var c = item.GetService<SoftwareContainer>();
                if (c != null && c.Software is PlcSoftware) { device = d; sw = (PlcSoftware)c.Software; return; }
            }
        }
        throw new Exception("no PLC found");
    }

    static void SetAddress(Project project, Device dev, string ip)
    {
        foreach (DeviceItem item in AllItems(dev.DeviceItems))
        {
            var ni = item.GetService<NetworkInterface>();
            if (ni == null || ni.Nodes.Count == 0) continue;
            Node node = ni.Nodes[0];
            node.SetAttribute("Address", ip);
            if (project.Subnets.Count > 0) node.ConnectToSubnet(project.Subnets[0]);
            else node.CreateAndConnectToSubnet("PN/IE_1");
            Log("PROFINET " + item.Name + " = " + ip);
            return;
        }
        throw new Exception("no PROFINET interface on the new CPU");
    }

    static List<FileInfo> ExportAll(IEnumerable<IEngineeringObject> objs, DirectoryInfo dir, string kind)
    {
        var files = new List<FileInfo>();
        int n = 0;
        foreach (var o in objs)
        {
            string name = (string)o.GetAttribute("Name");
            var f = new FileInfo(Path.Combine(dir.FullName, string.Format("{0}_{1:D3}_{2}.xml", kind, n++, Safe(name))));
            var m = o.GetType().GetMethod("Export", new[] { typeof(FileInfo), typeof(ExportOptions) });
            m.Invoke(o, new object[] { f, ExportOptions.WithDefaults });
            files.Add(f);
        }
        return files;
    }

    static string Safe(string s) { foreach (char c in Path.GetInvalidFileNameChars()) s = s.Replace(c, '_'); return s; }

    static IEnumerable<IEngineeringObject> AllTypes(PlcTypeGroup g)
    {
        foreach (PlcType t in g.Types) yield return t;
        var sys = g as PlcTypeSystemGroup;
        var groups = sys != null ? (IEnumerable<PlcTypeGroup>)sys.Groups : ((PlcTypeUserGroup)g).Groups;
        foreach (PlcTypeGroup sub in groups) foreach (var t in AllTypes(sub)) yield return t;
    }

    static IEnumerable<IEngineeringObject> AllTagTables(PlcTagTableGroup g)
    {
        foreach (PlcTagTable t in g.TagTables) yield return t;
        var sys = g as PlcTagTableSystemGroup;
        var groups = sys != null ? (IEnumerable<PlcTagTableGroup>)sys.Groups : ((PlcTagTableUserGroup)g).Groups;
        foreach (PlcTagTableGroup sub in groups) foreach (var t in AllTagTables(sub)) yield return t;
    }

    static IEnumerable<PlcBlock> AllBlocks(PlcBlockGroup g)
    {
        foreach (PlcBlock b in g.Blocks) yield return b;
        var sys = g as PlcBlockSystemGroup;
        var groups = sys != null ? (IEnumerable<PlcBlockGroup>)sys.Groups : ((PlcBlockUserGroup)g).Groups;
        foreach (PlcBlockGroup sub in groups) foreach (var b in AllBlocks(sub)) yield return b;
    }

    static IEnumerable<DeviceItem> AllItems(DeviceItemComposition items)
    {
        foreach (DeviceItem i in items)
        {
            yield return i;
            foreach (DeviceItem c in AllItems(i.DeviceItems)) yield return c;
        }
    }

    static void Report(string what, CompilerResult r)
    {
        Log(string.Format("{0}: {1} ({2} errors, {3} warnings)", what, r.State, r.ErrorCount, r.WarningCount));
        foreach (CompilerResultMessage m in r.Messages) Walk(m, 1);
    }

    static void Walk(CompilerResultMessage m, int depth)
    {
        if (m.ErrorCount > 0 || m.State == CompilerResultState.Error)
            Log(new string(' ', depth * 2) + m.Path + ": " + m.Description);
        foreach (CompilerResultMessage c in m.Messages) Walk(c, depth + 1);
    }
}
