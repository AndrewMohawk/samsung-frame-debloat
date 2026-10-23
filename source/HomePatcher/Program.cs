using Mono.Cecil;
using Mono.Cecil.Cil;
using System.Security.Cryptography;
using System.Text.Json;

if(args.Length is < 2 or > 3) throw new Exception("Expected source and output directories and optional gallery|cinema profile");
var src=args[0]; var dest=args[1]; var profile=args.Length==3?args[2]:"gallery";
if(profile is not ("gallery" or "cinema")) throw new Exception("Unknown Home profile");
Directory.CreateDirectory(dest);
string Sha(string p)=>Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(p))).ToLowerInvariant();
var report=new List<object>();
using var resolver=new DefaultAssemblyResolver();
resolver.AddSearchDirectory(src);
resolver.AddSearchDirectory(Environment.CurrentDirectory);
var homeStock=Sha(Path.Combine(src,"CompHome.dll"));
var terraStock=Sha(Path.Combine(src,"CompTerra.dll"));
var current2025=homeStock=="ec4541301a818efd308461c900efde0524f2243226c2db951b1f63674fcff35f" && terraStock=="b05655edcc7de8557e306cb980d4098ae2a1f79db69b0b215b2dfafc7b7fe9f1";
var legacy=homeStock=="861d6d2e309d8427f4d24f0e5dd28ddfa33fb0c7db60b321e215a454e08a9352" && terraStock=="f42d0e984844a5d8b6a096e60ecc28d99664d19fc73905a9398c8f8e71a81176";
if(!current2025 && !legacy) throw new Exception("Unrecognized original assembly pair");
foreach(var name in new[]{"CompHome.dll","CompTerra.dll"}) {
 var source=Path.Combine(src,name); var output=Path.Combine(dest,name);
 using var m=ModuleDefinition.ReadModule(source,new ReaderParameters{AssemblyResolver=resolver});
 if(m.Assembly.Name.HasPublicKey) throw new Exception("Unexpected strong-name signing");
 var changed=new List<string>();
 if(name=="CompHome.dll") {
  var ns="Tizen.Tv.App.CoBA.Components.Home.";
  MethodDefinition Method(string type,string name)=>m.GetType(ns+type).Methods.Single(x=>x.Name==name);
  void Replace(MethodDefinition md,params Instruction[] ins) {
   md.Body=new MethodBody(md);foreach(var i in ins)md.Body.Instructions.Add(i);changed.Add(md.FullName);
  }
  var uiSet=m.GetMemberReferences().OfType<MethodReference>().First(x=>x.Name=="set_UIJson");
  // Restore the top-level banner, use its stock image/text renderer instead of the advertising layer.
  Replace(Method("CompTopBanner","UpdateTopBannerType"),Instruction.Create(OpCodes.Ldc_I4_4),Instruction.Create(OpCodes.Ret));
  var cache=Method("CompTopBannerDefaultLayerCache","GetItems");
  var child=current2025
   ? cache.Body.Instructions.Single(x=>x.OpCode==OpCodes.Ldsfld && x.Operand is FieldReference f && f.DeclaringType.FullName==ns+"CompTopBannerDefaultTile" && f.Name=="CLASS_ID")
   : cache.Body.Instructions.Single(x=>x.OpCode==OpCodes.Ldsfld);
  child.Operand=m.GetType(ns+"CompTopBannerSetUpTile").Fields.Single(x=>x.Name=="CLASS_ID");
  changed.Add(cache.FullName+": use existing timer-driven tile");
  using var banner=ModuleDefinition.ReadModule("OwnerBanner.dll");
  var copied=CopyType(banner.GetType("TVAudit.OwnerBanner"),m);
  var json=copied.Methods.Single(x=>x.Name=="Json");
  if(current2025) foreach(var i in json.Body.Instructions.Where(x=>x.OpCode==OpCodes.Ldstr && x.Operand is string value && value.Contains("/run/frame-owner-home/banner.png"))) i.Operand=((string)i.Operand).Replace("/run/frame-owner-home/banner.png","/run/frame-owner-home-2025/banner.png");
  Replace(Method("CompTopBannerSetUpTileElement","Update"),Instruction.Create(OpCodes.Ldarg_0),Instruction.Create(OpCodes.Call,json),Instruction.Create(OpCodes.Call,uiSet),Instruction.Create(OpCodes.Ret));
  Replace(Method("CompTopBannerSetUpTile","OnSelected"),Instruction.Create(OpCodes.Ret));
  // Gallery keeps the application shelf large and first. Cinema restores
  // Samsung's compact launcher treatment and puts Continue Playing first.
  var galleryStyle="{\"extension\":{\"layer_type\":\"applist\",\"layer_style\":\"smallcontentnotitle01\",\"layer_height\":33,\"content_height\":23,\"title_height\":0,\"title_gap\":0,\"title_type\":\"none\",\"layer_focus_type\":\"lastposition\",\"description_type\":\"off\",\"focused_scale\":1.16,\"selected_scale\":1.08,\"scroll_type\":\"offset\",\"scroll_offset\":19,\"list_top_padding\":5,\"item_gap\":3,\"expected_width\":23,\"ui_version\":24,\"layer_gap\":3}}";
  Replace(Method("CompLauncherElement","Update"),Instruction.Create(OpCodes.Ldarg_0),Instruction.Create(OpCodes.Ldstr,galleryStyle),Instruction.Create(OpCodes.Call,uiSet),Instruction.Create(OpCodes.Ret));
  var launcherLayer=Method("CompLauncherLayerElement","Update");
  var launcherSizes=launcherLayer.Body.Instructions.Where(x=>x.OpCode==OpCodes.Ldc_I4_S && x.Operand is sbyte b && b==13).ToArray();
  if(launcherSizes.Length!=2)throw new Exception("Unexpected launcher size IL");
  foreach(var i in launcherSizes)i.Operand=(sbyte)23;
  changed.Add(launcherLayer.FullName+": 23 x 23 Gallery tiles");
  if(profile=="cinema") {
   var top=Method("CompTopBannerElement","Update");
   var topStyle=top.Body.Instructions.Single(x=>x.OpCode==OpCodes.Ldstr && x.Operand is string value && value=="topbanner02");
   topStyle.Operand="topbanner01";
   Replace(Method("CompLauncherElement","Update"),Instruction.Create(OpCodes.Ldarg_0),Instruction.Create(OpCodes.Ldstr,"{\"extension\":{\"layer_type\":\"applist\",\"layer_style\":\"applist02\"}}"),Instruction.Create(OpCodes.Call,uiSet),Instruction.Create(OpCodes.Ret));
   var largeSizes=launcherLayer.Body.Instructions.Where(x=>x.OpCode==OpCodes.Ldc_I4_S && x.Operand is sbyte b && b==23).ToArray();
   if(largeSizes.Length!=2)throw new Exception("Unexpected Gallery launcher size IL");
   foreach(var i in largeSizes)i.Operand=(sbyte)13;
   changed.Add(top.FullName+": compact Cinema banner");
   changed.Add(launcherLayer.FullName+": 13 x 13 Cinema tiles");
  }

 } else {
  var cb=m.GetType("ContentsBrowser.CBConfig");
  var original=cb.Methods.Single(x=>x.Name=="GetComponentIDAll");
  var listType=original.ReturnType;
  MethodReference Member(string n,int p)=>m.GetMemberReferences().OfType<MethodReference>().First(x=>x.Name==n && x.DeclaringType.FullName==listType.FullName && x.Parameters.Count==p);
  var remove=Member("Remove",1); var insert=Member("Insert",2);
  var eq=m.GetMemberReferences().OfType<MethodReference>().First(x=>x.DeclaringType.FullName=="System.String" && x.Name=="op_Equality");
  var helper=new TypeDefinition("TVAudit","HomeLayout",TypeAttributes.NotPublic|TypeAttributes.Abstract|TypeAttributes.Sealed,m.TypeSystem.Object);m.Types.Add(helper);
  var f=new MethodDefinition("Arrange",MethodAttributes.Public|MethodAttributes.Static,listType);
  f.Parameters.Add(new ParameterDefinition("rows",ParameterAttributes.None,listType));
  f.Parameters.Add(new ParameterDefinition("tab",ParameterAttributes.None,m.TypeSystem.String));helper.Methods.Add(f);
  var il=f.Body.GetILProcessor();
  var end=Instruction.Create(OpCodes.Ldarg_0);
  il.Emit(OpCodes.Ldarg_0);il.Emit(OpCodes.Brfalse,end);
  il.Emit(OpCodes.Ldarg_1);il.Emit(OpCodes.Ldstr,"ForYou");il.Emit(OpCodes.Call,eq);il.Emit(OpCodes.Brfalse,end);
  var contains=Member("Contains",1);var clear=Member("Clear",0);var add=Member("Add",1);
  if(profile=="cinema") {
   il.Emit(OpCodes.Ldarg_0);il.Emit(OpCodes.Callvirt,clear);
   foreach(var row in new[]{"d/continuewatchrow","d/launcher"}) {
    il.Emit(OpCodes.Ldarg_0);il.Emit(OpCodes.Ldstr,row);il.Emit(OpCodes.Callvirt,add);
   }
  } else {
   var appVar=new VariableDefinition(m.TypeSystem.Boolean);var cwVar=new VariableDefinition(m.TypeSystem.Boolean);
   f.Body.Variables.Add(appVar);f.Body.Variables.Add(cwVar);f.Body.InitLocals=true;
   il.Emit(OpCodes.Ldarg_0);il.Emit(OpCodes.Ldstr,"d/launcher");il.Emit(OpCodes.Callvirt,contains);il.Emit(OpCodes.Stloc,appVar);
   il.Emit(OpCodes.Ldarg_0);il.Emit(OpCodes.Ldstr,"d/continuewatchrow");il.Emit(OpCodes.Callvirt,contains);il.Emit(OpCodes.Stloc,cwVar);
   il.Emit(OpCodes.Ldarg_0);il.Emit(OpCodes.Callvirt,clear);
   foreach(var pair in new[]{(appVar,"d/launcher"),(cwVar,"d/continuewatchrow")}) {
    var next=Instruction.Create(OpCodes.Nop);il.Emit(OpCodes.Ldloc,pair.Item1);il.Emit(OpCodes.Brfalse,next);
    il.Emit(OpCodes.Ldarg_0);il.Emit(OpCodes.Ldstr,pair.Item2);il.Emit(OpCodes.Callvirt,add);il.Append(next);
   }
  }
  il.Append(end);il.Emit(OpCodes.Ret);
  var rets=original.Body.Instructions.Where(x=>x.OpCode==OpCodes.Ret).ToArray();
  if(rets.Length!=1)throw new Exception("Unexpected returns");
  // Replace ret with ldarg so branches that target the old ret still run the filter.
  rets[0].OpCode=OpCodes.Ldarg_0;
  original.Body.GetILProcessor().Append(Instruction.Create(OpCodes.Call,f));
  original.Body.GetILProcessor().Append(Instruction.Create(OpCodes.Ret));
  changed.Add(original.FullName+": filter the completed ForYou layout only");
  changed.Add(f.FullName+": only launcher and existing Continue Watching; omit recommendation and sponsored rows");
 }
 var mvidSeed=profile=="cinema" && current2025
  ? (name=="CompHome.dll"?"b7f37e47da6058fbc80ad763de99518db7bda0a27814043a9f92fce11dbd073d":"ae9d9b5c3e7d0da0a933a9764aead1f80ba0e37a982752493cf3dc11b2ce9bc4")+":cinema-native-v4"
  : Sha(source)+":frame-home-2025-v1:"+name;
 m.Mvid=current2025
  ? new Guid(SHA256.HashData(System.Text.Encoding.UTF8.GetBytes(mvidSeed))[..16])
  : Guid.NewGuid();
 m.Write(output);
 if(profile=="cinema" && current2025 && name=="CompHome.dll") {
  var normalized=output+".normalized";
  using(var reread=ModuleDefinition.ReadModule(output,new ReaderParameters{AssemblyResolver=resolver})) reread.Write(normalized);
  File.Move(normalized,output,true);
 }
 using var verify=ModuleDefinition.ReadModule(output);
 if(verify.AssemblyReferences.Any(a=>a.Name=="Mono.Cecil"))throw new Exception("Unexpected new runtime dependency");
 report.Add(new {profile,name,source_sha256=Sha(source),patched_sha256=Sha(output),mvid=verify.Mvid,changed});
}
File.WriteAllText(Path.Combine(dest,"patch-manifest.json"),JsonSerializer.Serialize(report,new JsonSerializerOptions{WriteIndented=true}));
Console.WriteLine(File.ReadAllText(Path.Combine(dest,"patch-manifest.json")));

static TypeDefinition CopyType(TypeDefinition source,ModuleDefinition m) {
 if(source.Fields.Count!=0 || source.NestedTypes.Count!=0)throw new Exception("Only fieldless helper supported");
 var t=new TypeDefinition(source.Namespace,source.Name,source.Attributes,m.ImportReference(source.BaseType));m.Types.Add(t);
 var methods=new Dictionary<MethodDefinition,MethodDefinition>();
 foreach(var sm in source.Methods) {
  var dm=new MethodDefinition(sm.Name,sm.Attributes,m.ImportReference(sm.ReturnType));
  foreach(var p in sm.Parameters)dm.Parameters.Add(new ParameterDefinition(p.Name,p.Attributes,m.ImportReference(p.ParameterType)));
  t.Methods.Add(dm);methods.Add(sm,dm);
 }
 foreach(var sm in source.Methods) {
  var dm=methods[sm];dm.Body=new MethodBody(dm){InitLocals=sm.Body.InitLocals,MaxStackSize=sm.Body.MaxStackSize};
  foreach(var v in sm.Body.Variables)dm.Body.Variables.Add(new VariableDefinition(m.ImportReference(v.VariableType)));
  var map=new Dictionary<Instruction,Instruction>();
  foreach(var si in sm.Body.Instructions) {var di=Instruction.Create(OpCodes.Nop);di.OpCode=si.OpCode;map[si]=di;dm.Body.Instructions.Add(di);}
  foreach(var si in sm.Body.Instructions) {
   object? op=si.Operand;
   map[si].Operand=op switch {
    Instruction target=>map[target], Instruction[] targets=>targets.Select(x=>map[x]).ToArray(),
    VariableDefinition v=>dm.Body.Variables[v.Index], ParameterDefinition p=>dm.Parameters[p.Index],
    MethodReference mr when mr.DeclaringType.FullName==source.FullName=>methods[source.Methods.Single(x=>x.FullName==mr.FullName)],
    MethodReference mr=>m.ImportReference(mr), FieldReference fr=>m.ImportReference(fr),TypeReference tr=>m.ImportReference(tr),
    _=>op
   };
  }
  foreach(var eh in sm.Body.ExceptionHandlers) dm.Body.ExceptionHandlers.Add(new ExceptionHandler(eh.HandlerType){TryStart=map[eh.TryStart],TryEnd=eh.TryEnd==null?null:map[eh.TryEnd],HandlerStart=map[eh.HandlerStart],HandlerEnd=eh.HandlerEnd==null?null:map[eh.HandlerEnd],FilterStart=eh.FilterStart==null?null:map[eh.FilterStart],CatchType=eh.CatchType==null?null:m.ImportReference(eh.CatchType)});
 }
 return t;
}
