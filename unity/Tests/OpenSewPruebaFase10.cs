// SPDX-License-Identifier: GPL-3.0-or-later
// OpenSew - prueba de la Fase 10 en Unity: ropa ya hecha (de Booth) pasada de
// un avatar a otro con refit.py, instalada y movida en Play. Es la prueba de
// la fase 9 con estos cambios: prendas en Assets/OpenSew/Fase10/, todas
// levantan además los brazos 70°, el segundo mapa UV (Fabric) solo se anota
// (una prenda reajustada no lo tiene), y se puede lanzar sin tocar Unity:
//   Unity.exe -projectPath ... -executeMethod OpenSew.EditorTools.OpenSewPruebaFase10.Ejecutar -opensewQuit
// (-opensewQuit cierra Unity al terminar). Resultado en Logs/opensew_fase10.txt.
// Con OpenSewPruebaFase10.EjecutarConjuntos, los conjuntos completos puestos a la
// vez: Logs/opensew_fase10_conjuntos.txt y capturas en Logs/fase10_conjuntos/.
//
// Lo que sigue es la cabecera de la prueba de la fase 9, de la que sale:
// OpenSew - prueba de la Fase 10 en Unity: ropa ya hecha (de Booth) pasada de
// un avatar a otro con refit.py, instalada y movida en Play. Es la prueba de
// la fase 9 con estos cambios: prendas en Assets/OpenSew/Fase10/, todas
// levantan además los brazos 70°, el segundo mapa UV (Fabric) solo se anota
// (una prenda reajustada no lo tiene), y se puede lanzar sin tocar Unity:
//   Unity.exe -projectPath ... -executeMethod OpenSew.EditorTools.OpenSewPruebaFase10.Ejecutar -opensewQuit
// (-opensewQuit cierra Unity al terminar). Resultado en Logs/opensew_fase10.txt.
//
// Lo que sigue es la cabecera de la prueba de la fase 9, de la que sale:
// OpenSew - prueba de la Fase 9 en Unity: la ropa cosida con el código de la
// fase 9 sobre The Beast, MANUKA y Hanka, instalada y movida en Play.
//
// Tools > OpenSew > Prueba Fase 9:
//   0. si The Beast no está en el proyecto, importa Poiyomi y The Beast sin
//      diálogo y sigue cuando Unity termina de importar y recompilar;
//   1. por cada FBX de Assets/OpenSew/Fase9/ (el avatar sale del nombre:
//      TheBeast_TANK -> The Beast): escena nueva con el prefab del avatar y la
//      prenda instalada con OutfitInstaller (lilToon + Setup Outfit de Modular
//      Avatar); comprueba instalada, UVs y MA Mesh Cutter;
//   2. Play: huesos fusionados, piel quitada bajo la prenda y un paso de
//      caminar de 2 s (muslos ±30°, rodillas, brazos bajados y balanceándose):
//      la tela pegada sigue al cuerpo, ningún vértice se aleja de él, ninguno
//      sale disparado ni estira sus aristas; en el underbust, además, levanta
//      los brazos 70°;
//   3. capturas en Logs/fase9/<prenda>_*.png.
// Resultado en Logs/opensew_fase10.txt (líneas ok / FAIL y "==== Fin: N fallos").
// Usa SessionState para seguir entre recargas de dominio (importar paquetes,
// entrar y salir de Play).
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace OpenSew.EditorTools
{
    [InitializeOnLoad]
    static class OpenSewPruebaFase10
    {
        const string Dir = "Assets/OpenSew/Fase10";
        const string Pkgs = @"E:\assets\DOWNLOADS\The Beast 1.0";
        static readonly string PoiPkg = Path.Combine(Pkgs, "poi_Toon_7.3.50_UpTo_9.2.79.unitypackage");
        static readonly string BeastPkg = Path.Combine(Pkgs, "The Beast_1.0.unitypackage");
        // the avatar's own clothes, hidden in Play (the names Blender drops too)
        static readonly string[] Drop = ("coat,jacket,tops,pants,belt,accessories,tanktop,tsyatu,outer,hat,arm cover,gloves,"
            + "necklace,shirt,inner,skinny,neckless,outfit,manuka_costume_apron,manuka_costume_apron_nameplate,"
            + "manuka_costume_shirt,manuka_costume_shorts,manuka_costume_tie,manuka_underwear_stocking").Split(',');

        // steps: 0 idle, 2 entering Play, 3 next garment due, 4 garment in edit mode,
        // 5 importing Poiyomi, 6 importing The Beast
        const string K = "OpenSew.F10.";
        static readonly string Out = Path.Combine(Directory.GetCurrentDirectory(), "Logs");
        static bool Sets => SessionState.GetInt(K + "Sets", 0) == 1;
        static string LogFile => Path.Combine(Out, Sets ? "opensew_fase10_conjuntos.txt" : "opensew_fase10.txt");
        static int frames;

        static int Step { get => SessionState.GetInt(K + "Step", 0); set => SessionState.SetInt(K + "Step", value); }

        static OpenSewPruebaFase10()
        {
            EditorApplication.playModeStateChanged += OnPlay;
            EditorApplication.update -= Watchdog;
            EditorApplication.update += Watchdog;
            int s = Step;
            if (SessionState.GetInt(K + "Pending", 0) == 1)   // reloaded while settling
            {
                settleT = 0;
                EditorApplication.update -= Settle;
                EditorApplication.update += Settle;
            }
            if (s == 2 && EditorApplication.isPlaying)        // reloaded inside Play: start the garment's move over
            {
                EditorApplication.delayCall += () =>
                {
                    Log("  (recarga de scripts dentro de Play: se retoma la prenda)");
                    frames = 0; phase = 0;
                    EditorApplication.update -= Tick;
                    EditorApplication.update += Tick;
                };
            }
            if (s == 3)                       // back from Play after a domain reload
                EditorApplication.delayCall += () => EditorApplication.delayCall += Next;
            if (s == 5 || s == 6)             // recompiled after a package import
            {
                waitStart = 0;
                EditorApplication.update -= WaitImport;
                EditorApplication.update += WaitImport;
            }
        }

        // back in edit mode with the next garment due and nothing started it:
        // seen when leaving Play reloads the scene backup (NDMF preview of an MA
        // Shape Changer) and the EnteredEditMode delayCall is lost
        static double due;
        static void Watchdog()
        {
            if (Step != 3 || EditorApplication.isPlayingOrWillChangePlaymode || EditorApplication.isCompiling || EditorApplication.isUpdating) { due = 0; return; }
            double now = EditorApplication.timeSinceStartup;
            if (due == 0) { due = now; return; }
            if (now - due < 3.0) return;
            due = 0;
            Next();
        }

        static void Log(string s)
        {
            Directory.CreateDirectory(Out);
            File.AppendAllText(LogFile, DateTime.Now.ToString("HH:mm:ss ") + s + Environment.NewLine);
        }

        static void Check(bool ok, string what)
        {
            Log((ok ? "  ok   " : "  FAIL ") + what);
            if (!ok) SessionState.SetInt(K + "Fails", SessionState.GetInt(K + "Fails", 0) + 1);
        }

        static void Finish(string why)
        {
            Step = 0;
            int n = SessionState.GetInt(K + "Fails", 0);
            Log("==== Fin: " + n + " fallos (" + why + ")");
            if (SessionState.GetInt(K + "Quit", 0) == 1)
                EditorApplication.delayCall += () => EditorApplication.Exit(n == 0 ? 0 : 1);
        }

        /// <summary>For -executeMethod: waits for the editor to settle, then runs.</summary>
        public static void Ejecutar() => Launch(0);

        /// <summary>The same, with whole outfits: all of a set's garments at once.</summary>
        public static void EjecutarConjuntos() => Launch(1);

        static void Launch(int sets)
        {
            SessionState.SetInt(K + "Sets", sets);
            SessionState.SetInt(K + "Quit", Environment.GetCommandLineArgs().Contains("-opensewQuit") ? 1 : 0);
            // first let Unity import what was copied in and recompile: a forced
            // reload inside Play loses the test's state (seen on the first garment)
            SessionState.SetInt(K + "Pending", 1);
            AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport);
            settleT = 0;
            EditorApplication.update -= Settle;
            EditorApplication.update += Settle;
        }

        static double settleT;
        static void Settle()
        {
            double now = EditorApplication.timeSinceStartup;
            if (EditorApplication.isCompiling || EditorApplication.isUpdating || settleT == 0) { settleT = now; return; }
            if (now - settleT < 15.0) return;
            EditorApplication.update -= Settle;
            SessionState.SetInt(K + "Pending", 0);
            Start();
        }

        [MenuItem("Tools/OpenSew/Prueba Fase 10")]
        static void MenuStart() { SessionState.SetInt(K + "Sets", 0); Start(); }

        [MenuItem("Tools/OpenSew/Prueba Fase 10 (conjuntos completos)")]
        static void MenuSets() { SessionState.SetInt(K + "Sets", 1); Start(); }

        static void Start()
        {
            if (EditorApplication.isPlaying) { Debug.LogError("OpenSew: sal de Play antes de la prueba"); return; }
            Directory.CreateDirectory(Out);
            File.WriteAllText(LogFile, "");
            SessionState.SetInt(K + "Fails", 0);
            SessionState.SetInt(K + "Idx", -1);
            SessionState.SetInt(K + "Retry", 0);
            Log("==== Prueba Fase 10 (Unity " + Application.unityVersion + ")");
            if (AvatarSource("TheBeast") == null && Fbxs().Any(p => Who(p) == "TheBeast"))
            {
                // The Beast's package needs Poiyomi: both without the dialog
                if (!File.Exists(BeastPkg)) { Check(false, "no encuentro " + BeastPkg); }
                else
                {
                    Log("  The Beast no está en el proyecto: importo los paquetes (tarda varios minutos)");
                    bool poi = AssetDatabase.FindAssets("t:Shader Poiyomi").Length > 0 || Directory.Exists("Assets/_PoiyomiShaders");
                    if (!poi && File.Exists(PoiPkg))
                    {
                        Step = 5;
                        Log("  importando " + Path.GetFileName(PoiPkg));
                        WaitFrom(); AssetDatabase.ImportPackage(PoiPkg, false);
                    }
                    else
                    {
                        Log(poi ? "  Poiyomi ya está en el proyecto" : "  FAIL no encuentro " + PoiPkg);
                        if (!poi) SessionState.SetInt(K + "Fails", SessionState.GetInt(K + "Fails", 0) + 1);
                        Step = 6;
                        Log("  importando " + Path.GetFileName(BeastPkg));
                        WaitFrom(); AssetDatabase.ImportPackage(BeastPkg, false);
                    }
                    return;
                }
            }
            Step = 3;
            Next();
        }

        static double waitStart;
        static void WaitFrom()
        {
            waitStart = EditorApplication.timeSinceStartup;
            EditorApplication.update -= WaitImport;
            EditorApplication.update += WaitImport;
        }

        /// <summary>Waits until Unity has been quiet (no import, no compile) for
        /// 10 s, then imports the next package or goes on with the test. Runs on
        /// whether the import reloaded the domain (scripts) or not.</summary>
        static void WaitImport()
        {
            if (EditorApplication.isCompiling || EditorApplication.isUpdating || waitStart == 0)
            { waitStart = EditorApplication.timeSinceStartup; return; }
            if (EditorApplication.timeSinceStartup - waitStart < 10.0) return;
            EditorApplication.update -= WaitImport;
            try
            {
                if (Step == 5)
                {
                    Check(!EditorUtility.scriptCompilationFailed, "Poiyomi importado y compilado");
                    Step = 6;
                    Log("  importando " + Path.GetFileName(BeastPkg));
                    WaitFrom(); AssetDatabase.ImportPackage(BeastPkg, false);
                    return;
                }
                if (Step == 6)
                {
                    var p = AvatarSource("TheBeast");
                    if (p == null && SessionState.GetInt(K + "Retry", 0) < 6)
                    {
                        // the import may still be landing: look again in a while
                        SessionState.SetInt(K + "Retry", SessionState.GetInt(K + "Retry", 0) + 1);
                        WaitFrom();
                        return;
                    }
                    bool compiled = !EditorUtility.scriptCompilationFailed;
                    Check(compiled, "The Beast importado y los scripts compilan"
                                    + (compiled ? "" : " (mira la consola: sin compilar no se puede entrar en Play)"));
                    Check(p != null, "The Beast en el proyecto: " + (p ?? "ni prefab ni escena"));
                    Step = 3;
                    Next();
                }
            }
            catch (Exception e) { Log("EXCEPCION: " + e); Finish("excepción al importar"); }
        }

        static string[] Fbxs() =>
            AssetDatabase.FindAssets("t:Model", new[] { Dir })
                .Select(AssetDatabase.GUIDToAssetPath).Where(p => p.EndsWith(".fbx")).OrderBy(p => p).ToArray();

        // the avatar from the FBX's name: TheBeast_TANK -> TheBeast
        static string Who(string fbx) => Path.GetFileNameWithoutExtension(fbx).Split('_')[0];

        static string Norm(string s) => new string(s.Where(char.IsLetterOrDigit).ToArray()).ToLowerInvariant();

        static GameObject AvatarPrefab(string who)
        {
            // the prefabs used in earlier phases first, then any avatar prefab
            // whose name holds the avatar's (lilToon first, then Poiyomi: Booth
            // avatars often ship one per shader), skipping Quest/PhysBone-less copies
            var known = new Dictionary<string, string>
            {
                { "manuka", "Assets/MANUKA/Prefab/MANUKA_lilToon.prefab" },
                { "hanka", "Assets/StudioYONO/Hanka-斑霞-/Prefab/Hanka.prefab" },
            };
            string w = Norm(who);
            if (known.TryGetValue(w, out var kp))
            {
                var g = AssetDatabase.LoadAssetAtPath<GameObject>(kp);
                if (g != null) return g;
            }
            foreach (var path in AssetDatabase.FindAssets("t:Prefab").Select(AssetDatabase.GUIDToAssetPath)
                         .Where(p => p.StartsWith("Assets/") && !p.Contains("_OpenSew/") && !p.StartsWith("Assets/OpenSew"))
                         .OrderBy(p => p.IndexOf("quest", StringComparison.OrdinalIgnoreCase) >= 0 ? 1 : 0)
                         .ThenBy(p => p.IndexOf("liltoon", StringComparison.OrdinalIgnoreCase) >= 0 ? 0
                                    : p.IndexOf("poi", StringComparison.OrdinalIgnoreCase) >= 0 ? 1 : 2)
                         .ThenBy(p => p.Length))
            {
                if (Norm(Path.GetFileNameWithoutExtension(path)).IndexOf(w, StringComparison.Ordinal) < 0) continue;
                var go = AssetDatabase.LoadAssetAtPath<GameObject>(path);
                if (go != null && go.GetComponents<Component>().Any(c => c != null && c.GetType().Name == "VRCAvatarDescriptor"))
                    return go;
            }
            return null;
        }

        /// <summary>Where the avatar comes from: its prefab, or else the scene it
        /// ships in (The Beast has no avatar prefab: it comes in "_OPEN ME Avatar
        /// Scene - The Beast.unity", with VRCFury components that a prefab could
        /// not even be saved with while VRCFury is missing).</summary>
        static string AvatarSource(string who)
        {
            var p = AvatarPrefab(who);
            if (p != null) return AssetDatabase.GetAssetPath(p);
            string w = Norm(who);
            return AssetDatabase.FindAssets("t:Scene").Select(AssetDatabase.GUIDToAssetPath)
                .Where(s => s.StartsWith("Assets/") && !s.StartsWith("Assets/OpenSew")
                            && Norm(Path.GetFileNameWithoutExtension(s)).Contains(w))
                .OrderBy(s => s.Length).FirstOrDefault();
        }

        /// <summary>A fresh scene with the avatar in it: the prefab in a new
        /// scene, or the avatar's own scene opened (saved later under
        /// Fase9/Escenas, so the original file is not touched).</summary>
        static GameObject PlaceAvatar(string src)
        {
            if (src.EndsWith(".prefab"))
            {
                EditorSceneManager.NewScene(NewSceneSetup.DefaultGameObjects, NewSceneMode.Single);
                return (GameObject)PrefabUtility.InstantiatePrefab(AssetDatabase.LoadAssetAtPath<GameObject>(src));
            }
            var scene = EditorSceneManager.OpenScene(src, OpenSceneMode.Single);
            var descs = scene.GetRootGameObjects().SelectMany(g => g.GetComponentsInChildren<Component>(true))
                .Where(c => c != null && c.GetType().Name == "VRCAvatarDescriptor").ToList();
            if (descs.Count > 1) Log("  la escena tiene " + descs.Count + " avatares: " + string.Join(", ", descs.Select(d => d.name)));
            var desc = descs.FirstOrDefault(d => d.gameObject.activeInHierarchy) ?? descs.FirstOrDefault();
            if (desc == null) return null;
            // only this avatar in Play: the others would be built and found too
            foreach (var d in descs) if (d != desc) d.gameObject.SetActive(false);
            desc.gameObject.SetActive(true);
            return desc.gameObject;
        }

        static void Skip()
        {
            Step = 3;
            EditorApplication.delayCall += Next;
        }

        static void Next()
        {
            if (Step != 3) return;            // already handled (reload and play event both call this)
            Step = 4;
            if (Sets) { NextSet(); return; }
            try
            {
                var list = Fbxs();
                int i = SessionState.GetInt(K + "Idx", -1) + 1;
                SessionState.SetInt(K + "Idx", i);
                if (list.Length == 0) { Check(false, "no hay FBX en " + Dir); Finish("sin prendas"); return; }
                if (i >= list.Length) { Finish(list.Length + " prendas"); return; }
                var path = list[i];
                string name = Path.GetFileNameWithoutExtension(path);
                Log("---- " + name);
                var src = AvatarSource(Who(path));
                Check(src != null, "avatar " + Who(path) + ": " + (src ?? "ni prefab ni escena"));
                if (src == null) { Skip(); return; }
                var avatar = PlaceAvatar(src);
                Check(avatar != null, "avatar en la escena: " + (avatar ? avatar.name : "sin VRC Avatar Descriptor"));
                if (avatar == null) { Skip(); return; }
                var scene = avatar.scene;
                var model = AssetDatabase.LoadAssetAtPath<GameObject>(path);
                string report;
                var outfit = OutfitInstaller.Install(avatar, model, true, true, out report);
                var smr = outfit ? outfit.GetComponentsInChildren<SkinnedMeshRenderer>(true) : new SkinnedMeshRenderer[0];
                Check(smr.Length > 0, "instalada (" + report.Split('\n').Length + " líneas de informe)");
                foreach (var l in report.Split('\n')) Log("    | " + l);
                if (smr.Length == 0) { Skip(); return; }
                var mesh = smr[0].sharedMesh;
                SessionState.SetInt(K + "Verts", mesh.vertexCount);
                var uv = mesh.uv;
                bool uvOk = uv.Length == mesh.vertexCount && uv.All(u => u.x >= 0f && u.x <= 1f && u.y >= 0f && u.y <= 1f);
                Check(uvOk, "UVs en uv0 dentro de 0..1 (" + uv.Length + " de " + mesh.vertexCount + ")");
                Log("  segundo mapa UV: " + (mesh.uv2 != null && mesh.uv2.Length == mesh.vertexCount ? "sí" : "no (prenda reajustada: no hace falta)"));
                int tris = mesh.triangles.Length / 3;
                Check(tris <= 20000, "triángulos: " + tris);
                var cutGo = outfit.transform.Find("OpenSew_OcultarCuerpo");
                var cutter = cutGo ? cutGo.GetComponents<Component>().FirstOrDefault(c => c != null && c.GetType().Name == "ModularAvatarMeshCutter") : null;
                int filters = cutGo ? cutGo.GetComponents<Component>().Count(c => c != null && c.GetType().Name == "VertexFilterByMaskComponent") : 0;
                // a garment that covers no skin (a ring, a tie) exports no mask
                string metaPath = Path.ChangeExtension(path, null) + ".opensew.json";
                bool wantCut = File.Exists(metaPath) && File.ReadAllText(metaPath).Contains("\"file\"");
                if (wantCut || cutter != null) Check(cutter != null && filters > 0, "MA Mesh Cutter con " + filters + " máscara(s) en la prenda");
                else Log("  sin máscara del cuerpo: la prenda no tapa piel (no hace falta Mesh Cutter)");
                SessionState.SetInt(K + "WantCut", wantCut || cutter != null ? 1 : 0);
                string refPath = "";
                if (cutter != null)
                {
                    var o = cutter.GetType().GetProperty("Object").GetValue(cutter);
                    refPath = (string)o.GetType().GetField("referencePath").GetValue(o);
                }
                var bodyT = refPath != "" ? avatar.transform.Find(refPath) : null;
                var bodyR = bodyT ? bodyT.GetComponent<SkinnedMeshRenderer>() : null;
                if (cutter != null) Check(bodyR != null, "el cutter apunta al cuerpo: " + refPath);
                // no cutter: the body named in the .opensew.json, else one named
                // like a body, else the biggest
                string metaBody = null;
                if (File.Exists(metaPath))
                {
                    var mm = System.Text.RegularExpressions.Regex.Match(File.ReadAllText(metaPath), "\"body\"\\s*:\\s*\"([^\"]+)\"");
                    if (mm.Success) metaBody = mm.Groups[1].Value;
                }
                if (bodyR == null)
                    bodyR = avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true)
                        .Where(r => r.sharedMesh && !r.transform.IsChildOf(outfit.transform))
                        .OrderByDescending(r => r.name == metaBody ? 2 : r.name.ToLowerInvariant().Contains("body") ? 1 : 0)
                        .ThenByDescending(r => r.sharedMesh.vertexCount).First();
                // what Play needs to rebuild the whole body (Mesh Cutter takes the skin
                // under the garment away there): the mesh asset and its bones by path
                SessionState.SetString(K + "Body", bodyR.name);
                SessionState.SetString(K + "BodyPath", AnimationUtility.CalculateTransformPath(bodyR.transform, avatar.transform));
                SessionState.SetString(K + "BodyMesh", AssetDatabase.GetAssetPath(bodyR.sharedMesh) + "|" + bodyR.sharedMesh.name);
                SessionState.SetString(K + "BodyBones", string.Join("|", bodyR.bones.Select(b => b ? AnimationUtility.CalculateTransformPath(b, avatar.transform) : "")));
                SessionState.SetInt(K + "BodyTris", bodyR.sharedMesh.triangles.Length / 3);
                SessionState.SetString(K + "Name", name);
                AssetDatabase.SaveAssets();
                Directory.CreateDirectory(Dir + "/Escenas");
                EditorSceneManager.SaveScene(scene, Dir + "/Escenas/" + name + ".unity");
                Step = 2;
                EditorApplication.EnterPlaymode();
            }
            catch (Exception e) { Log("EXCEPCION: " + e); SessionState.SetInt(K + "Fails", SessionState.GetInt(K + "Fails", 0) + 1); Skip(); }
        }

        static void OnPlay(PlayModeStateChange st)
        {
            if (st == PlayModeStateChange.EnteredPlayMode && Step == 2)
            {
                frames = 0; phase = 0;
                EditorApplication.update -= Tick;
                EditorApplication.update += Tick;
            }
            if (st == PlayModeStateChange.EnteredEditMode && Step == 3) EditorApplication.delayCall += Next;
            // Play refused (compile errors) or left by hand: go on with the next garment
            if (st == PlayModeStateChange.EnteredEditMode && Step == 2)
            {
                Check(false, "no se pudo entrar en Play o se salió antes de tiempo");
                Step = 3; EditorApplication.delayCall += Next;
            }
        }

        // ---------------------------------------------------------------- Play

        static Transform root; static Animator anim; static SkinnedMeshRenderer cloth, bodyProxy;
        static string garment; static bool underbust;
        static int phase, step; static double lastSample; static int snapsDone;
        static Transform[] poseBones; static Quaternion[] restLocal;
        static float downL, downR;
        static Vector3[] clothRest, bodyRest; static float[] dRest; static float restMax;
        static int[] edgeA, edgeB; static float[] edgeLen;
        // worst values over the move
        static float wTightGrowP98, wTightGrowMax, wFar, wStretchP99, wStretchMax, wMove, wBodyMove;
        static int wNaN, samples, tightCount;
        static string wFarAt, wStretchAt, wTightAt;

        static void Tick()
        {
            frames++;
            try
            {
                if (phase == 0)
                {
                    if (frames == 24) { Prep(); shotTime = Time.time; }
                    // Prep moves the avatar more than a metre at once: the chest's
                    // PhysBones are still bouncing for a while, and a rest pose
                    // measured then showed up as stretch of the cloth later
                    else if (frames < 30 || Time.time < shotTime + 2f) return;
                    else if (Sets) { shots = null; SetShots(); phase = shots != null ? 3 : 9; step = 0; }
                    else { Setup(); phase = cloth != null ? 1 : 9; step = 0; lastSample = -1; snapsDone = 0; }
                    return;
                }
                if (phase == 3)
                {
                    // one pose, two seconds for PhysBones to settle and the skinning to catch up with
                    // it (once a frame), then its pictures
                    if (step % 2 == 0) { shots[step / 2].pose(); shotTime = Time.time; step++; }
                    else if (Time.time >= shotTime + 2f) { shots[step / 2].snap(); step++; }
                    if (step >= 2 * shots.Count) { Log("  capturas: " + shots.Count + " poses, 8 lados"); phase = 9; }
                    return;
                }
                // a fixed step, not the clock: in real time the coat, slow to
                // measure, got 4 samples of the walk and the tie 25
                double t = 0.05 * step++;
                if (phase == 1)                    // walk, 2 s: two strides
                {
                    if (t >= 2.0)
                    {
                        Pose(2.0, 0f); Sample("paso");
                        ReportMove("paso de caminar 2 s");
                        phase = underbust ? 2 : 9; step = 0; lastSample = -1; snapsDone = 0;
                        ResetWorst();
                        return;
                    }
                    Pose(t, 0f);
                    if (t - lastSample >= 0.04) { Sample("paso t=" + t.ToString("0.00")); lastSample = t; }
                    if (snapsDone == 0 && t >= 0.25) { Snap("2_paso_a_lado", 90); Snap("2_paso_a_frente", 20); snapsDone = 1; }
                    if (snapsDone == 1 && t >= 0.75) { Snap("3_paso_b_lado", 90); Snap("3_paso_b_espalda", 200); snapsDone = 2; }
                }
                else if (phase == 2)               // underbust: arms up 70°, 1.2 s
                {
                    float up = 70f * Mathf.Clamp01((float)t / 0.8f);
                    if (t >= 1.2)
                    {
                        Pose(-1, 70f); Sample("brazos 70°");
                        Snap("4_brazos_arriba_frente", 0); Snap("4_brazos_arriba_lado", 90); Snap("4_brazos_arriba_espalda", 180);
                        ReportMove("levantar los brazos 70°");
                        phase = 9;
                        return;
                    }
                    Pose(-1, up);
                    if (t - lastSample >= 0.04) { Sample("brazos " + up.ToString("0") + "°"); lastSample = t; }
                }
                if (phase != 9) return;
            }
            catch (Exception e) { Log("EXCEPCION en Play: " + e); SessionState.SetInt(K + "Fails", SessionState.GetInt(K + "Fails", 0) + 1); phase = 9; }
            if (phase == 9)
            {
                EditorApplication.update -= Tick;
                if (bodyProxy) UnityEngine.Object.Destroy(bodyProxy.gameObject);
                Step = 3;
                EditorApplication.ExitPlaymode();
            }
        }

        static bool Hidden(string n)
        {
            n = n.ToLowerInvariant();
            return Drop.Contains(n);
        }

        /// <summary>The avatar's animator off, its own clothes hidden and the
        /// shrink keys its prefab set for them undone. Skinning catches up with
        /// blendshape changes only on the next frames.</summary>
        static void Prep()
        {
            var desc = UnityEngine.Object.FindObjectsOfType<Component>().FirstOrDefault(c => c != null && c.GetType().Name == "VRCAvatarDescriptor");
            if (desc == null) return;
            var a = desc.GetComponent<Animator>();
            if (a) a.enabled = false;
            int verts = SessionState.GetInt(K + "Verts", -1);
            if (SessionState.GetBool(K + "ListedR", false) == false)
            {
                SessionState.SetBool(K + "ListedR", true);
                foreach (var r in desc.GetComponentsInChildren<SkinnedMeshRenderer>(true))
                    Log("  renderer " + r.name + " v" + (r.sharedMesh ? r.sharedMesh.vertexCount : 0) + " [" + string.Join(",", r.sharedMaterials.Where(m => m).Select(m => m.name)) + "]" + (Hidden(r.name) ? " (se oculta)" : "")
                        + (r.sharedMesh ? " keys: " + string.Join(", ", Enumerable.Range(0, r.sharedMesh.blendShapeCount).Where(k => r.GetBlendShapeWeight(k) > 0.5f).Select(k => r.sharedMesh.GetBlendShapeName(k) + " " + r.GetBlendShapeWeight(k).ToString("0"))) : ""));
            }
            foreach (var r in desc.GetComponentsInChildren<SkinnedMeshRenderer>(true))
            {
                if (r.sharedMesh && r.sharedMesh.vertexCount == verts || r.name.StartsWith("Refit_")) continue;
                if (Hidden(r.name)) { r.enabled = false; r.gameObject.SetActive(false); continue; }   // VRCFury turned The Beast's Outfit back on
                if (r.sharedMesh)
                    for (int k = 0; k < r.sharedMesh.blendShapeCount; k++)
                        if (r.sharedMesh.GetBlendShapeName(k).StartsWith("Shrink", StringComparison.OrdinalIgnoreCase))
                            r.SetBlendShapeWeight(k, 0f);
            }
            BindPose(desc.transform);
            WholeSkin(desc.transform);
        }

        /// <summary>Poiyomi's UDIM discard off: The Beast's material throws away
        /// the skin under its own clothes, and with them hidden he had no legs.</summary>
        static void WholeSkin(Transform avatar)
        {
            int n = 0;
            foreach (var r in avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true))
            {
                if (r.name.StartsWith("Refit_")) continue;
                // what the animator animated stays in the property block after
                // it is off, and wins over the material
                if (r.HasPropertyBlock())
                {
                    r.SetPropertyBlock(null);
                    for (int i = 0; i < r.sharedMaterials.Length; i++) r.SetPropertyBlock(null, i);
                }
                var mats = r.materials;
                foreach (var mat in mats)
                {
                    if (!mat) continue;
                    var sh = mat.shader;
                    for (int i = 0; i < sh.GetPropertyCount(); i++)
                    {
                        var p = sh.GetPropertyName(i);
                        if (!p.StartsWith("_UDIMDiscardRow") || mat.GetFloat(p) == 0f) continue;
                        mat.SetFloat(p, 0f); n++;
                    }
                }
            }
            if (n > 0) Log("  el material del avatar descartaba piel en " + n + " zonas UDIM: se muestran para la prueba");
        }

        /// <summary>The skeleton back in the body's bind pose, the pose the
        /// garment was refitted in: The Beast's scene animator left him
        /// crouched (thighs 26° forward, knees 55°) and the walk started from
        /// there, thighs pressed into the coat.</summary>
        static void BindPose(Transform avatar)
        {
            var body = avatar.GetComponentsInChildren<SkinnedMeshRenderer>(true)
                .Where(r => r.sharedMesh && r.bones != null && r.bones.Length > 0 && r.sharedMesh.bindposes.Length == r.bones.Length)
                .OrderByDescending(r => r.name.ToLowerInvariant().Contains("body") ? 1 : 0).ThenByDescending(r => r.bones.Length).FirstOrDefault();
            if (body == null) return;
            var bp = body.sharedMesh.bindposes;
            var m = body.transform.localToWorldMatrix;
            var order = Enumerable.Range(0, bp.Length).Where(i => body.bones[i])
                .OrderBy(i => { int d = 0; for (var p = body.bones[i]; p; p = p.parent) d++; return d; });
            int n = 0;
            foreach (int i in order)
            {
                // rotations only: the bones keep their places and the avatar
                // its proportions
                body.bones[i].rotation = (m * bp[i].inverse).rotation;
                n++;
            }
            // and the whole of it back where it was bound: its animator had
            // left the hips lower than that
            var an = avatar.GetComponent<Animator>();
            var hip = an && an.isHuman ? an.GetBoneTransform(HumanBodyBones.Hips) : null;
            int hi = hip ? Array.IndexOf(body.bones, hip) : -1;
            if (hi >= 0)
            {
                Vector3 goal = (m * bp[hi].inverse).GetColumn(3);
                Log("  cadera a " + Cm(Vector3.Distance(hip.position, goal)) + " de su sitio: se recoloca");
                hip.position = goal;
            }
            float off = order.Max(i => Vector3.Distance(body.bones[i].position, (m * bp[i].inverse).GetColumn(3)));
            Log("  esqueleto en la pose de enlace del cuerpo (" + n + " huesos de " + body.name + "; solo giros, a " + Cm(off) + " como mucho de su sitio; peores: "
                + string.Join(", ", order.OrderByDescending(i => Vector3.Distance(body.bones[i].position, (m * bp[i].inverse).GetColumn(3))).Take(5)
                    .Select(i => body.bones[i].name + " " + Cm(Vector3.Distance(body.bones[i].position, (m * bp[i].inverse).GetColumn(3))))) + ")");
        }

        static void Setup()
        {
            garment = SessionState.GetString(K + "Name", "prenda");
            underbust = true;   // fase 10: every refitted garment also raises the arms
            cloth = null; bodyProxy = null;
            var desc = UnityEngine.Object.FindObjectsOfType<Component>().FirstOrDefault(c => c != null && c.GetType().Name == "VRCAvatarDescriptor");
            Check(desc != null, "avatar en Play");
            if (desc == null) return;
            root = desc.transform; anim = root.GetComponent<Animator>();
            int verts = SessionState.GetInt(K + "Verts", -1);

            cloth = root.GetComponentsInChildren<SkinnedMeshRenderer>(true).FirstOrDefault(r => r.sharedMesh && r.sharedMesh.vertexCount == verts);
            Check(cloth != null, "prenda presente en Play");
            if (cloth == null) return;
            Check(anim != null && anim.isHuman, "avatar humanoide (Animator con Avatar humano)");
            if (anim == null || !anim.isHuman) { cloth = null; return; }
            anim.enabled = false;
            var hips = anim.GetBoneTransform(HumanBodyBones.Hips);
            int own = cloth.bones.Count(b => b && b.name.EndsWith("_OpenSew"));
            Check(own == 0 && cloth.bones.All(b => b && b.IsChildOf(hips)),
                  "huesos fusionados con los del avatar (" + cloth.bones.Length + ", " + own + " sin fusionar)");

            // Mesh Cutter: polygons deleted (fewer triangles) or collapsed in Play
            string bodyName = SessionState.GetString(K + "Body", "");
            var bodies = root.GetComponentsInChildren<SkinnedMeshRenderer>(true).Where(r => r.name == bodyName).ToList();
            var body = bodies.FirstOrDefault(r => r.gameObject.activeInHierarchy && r.enabled) ?? bodies.FirstOrDefault();
            int before = SessionState.GetInt(K + "BodyTris", 0), after = -1, hidden = 0;
            if (body && body.sharedMesh)
            {
                var bm = new Mesh(); body.BakeMesh(bm, true);
                var v = bm.vertices; var t = bm.triangles; after = t.Length / 3;
                for (int k = 0; k < t.Length; k += 3)
                {
                    Vector3 a = v[t[k]], b = v[t[k + 1]], c = v[t[k + 2]];
                    float area = Vector3.Cross(b - a, c - a).magnitude;
                    if (float.IsNaN(area) || float.IsInfinity(area) || area < 1e-12f) hidden++;
                }
                UnityEngine.Object.Destroy(bm);
            }
            if (SessionState.GetInt(K + "WantCut", 1) == 0) Log("  cuerpo entero: " + before + " triángulos (sin Mesh Cutter)");
            else Check(body != null && (after < before || hidden > 0),
                  "Mesh Cutter quitó piel bajo la prenda: cuerpo " + before + " -> " + after + " triángulos, " + hidden + " ocultos");

            bodyProxy = BuildBodyProxy(body);
            Check(bodyProxy != null, "cuerpo entero (sin Mesh Cutter) para medir distancias: "
                                     + (bodyProxy ? bodyProxy.sharedMesh.vertexCount + " vértices" : "no se pudo"));
            if (bodyProxy == null) { cloth = null; return; }

            // the bones the walk moves, their rest rotations, and how far down the
            // arms go: to 60° below the horizontal from whatever the rest pose is
            var ids = new[] { HumanBodyBones.LeftUpperLeg, HumanBodyBones.RightUpperLeg, HumanBodyBones.LeftLowerLeg,
                              HumanBodyBones.RightLowerLeg, HumanBodyBones.LeftUpperArm, HumanBodyBones.RightUpperArm,
                              HumanBodyBones.LeftLowerArm, HumanBodyBones.RightLowerArm };
            poseBones = ids.Select(anim.GetBoneTransform).ToArray();
            Check(poseBones.All(b => b != null), "huesos de piernas y brazos en el Animator");
            if (poseBones.Any(b => b == null)) { cloth = null; return; }
            restLocal = poseBones.Select(b => b.localRotation).ToArray();
            {   // the avatar's own stance in its scene (The Beast: not the bind pose)
                Func<Transform, Transform, string> ang = (a, b2) => { var d = (b2.position - a.position).normalized; return "lado " + (Mathf.Asin(Vector3.Dot(d, root.right)) * Mathf.Rad2Deg).ToString("0") + "°, delante " + (Mathf.Asin(Vector3.Dot(d, root.forward)) * Mathf.Rad2Deg).ToString("0") + "°"; };
                Log("  piernas en reposo: izq " + ang(poseBones[0], poseBones[2]) + "; der " + ang(poseBones[1], poseBones[3]) + "; rodillas izq " + ang(poseBones[2], anim.GetBoneTransform(HumanBodyBones.LeftFoot)) + "; der " + ang(poseBones[3], anim.GetBoneTransform(HumanBodyBones.RightFoot)));
            }
            downL = ArmDown(poseBones[4], poseBones[6]);
            downR = ArmDown(poseBones[5], poseBones[7]);
            Log("  brazos en reposo a " + (60f - downL).ToString("0") + "° / " + (60f - downR).ToString("0")
                + "° bajo la horizontal: se bajan " + downL.ToString("0") + "° / " + downR.ToString("0") + "° para caminar");

            // rest: cloth, body, the distance of each cloth vertex to the skin
            clothRest = BakeWorld(cloth);
            bodyRest = BakeWorld(bodyProxy);
            var grid = new Grid(bodyRest, bodyProxy.sharedMesh.triangles);
            dRest = clothRest.Select(p => grid.Nearest(p)).ToArray();
            restMax = dRest.Where(d => !float.IsInfinity(d)).DefaultIfEmpty(0f).Max();
            tightCount = dRest.Count(d => d <= 0.025f);
            Log("  en reposo: " + clothRest.Length + " vértices de tela, " + tightCount + " pegados al cuerpo (<= 2,5 cm), el más lejano a "
                + (restMax * 100).ToString("0.0") + " cm de la piel");
            var tri = cloth.sharedMesh.triangles; var edges = new HashSet<long>();
            for (int k = 0; k < tri.Length; k += 3)
                for (int e = 0; e < 3; e++)
                {
                    int a = tri[k + e], b = tri[k + (e + 1) % 3];
                    edges.Add(a < b ? ((long)a << 32) | (uint)b : ((long)b << 32) | (uint)a);
                }
            edgeA = edges.Select(e => (int)(e >> 32)).ToArray();
            edgeB = edges.Select(e => (int)(e & 0xffffffff)).ToArray();
            edgeLen = edgeA.Select((a, k) => (clothRest[a] - clothRest[edgeB[k]]).magnitude).ToArray();
            ResetWorst();
            Snap("1_reposo_frente", 0); Snap("1_reposo_tres_cuartos", 40); Snap("1_reposo_espalda", 180);
        }

        // ------------------------------------------------------- whole outfits

        // inside out
        static readonly string[][] Outfits =
        {
            new[] { "Hanka", "Ring", "Tops", "Pants", "Jacket", "Boots", "Belt", "Coat" },
            new[] { "Manuka", "Stocking", "Shirt", "Tie", "Shorts", "Shoes", "Apron" },
        };
        // garment k's flat colour; white is everything else of the avatar
        static readonly Color32[] Flat =
        {
            new Color32(255, 0, 0, 255), new Color32(0, 0, 255, 255), new Color32(255, 255, 0, 255), new Color32(0, 255, 0, 255),
            new Color32(0, 255, 255, 255), new Color32(255, 0, 255, 255), new Color32(128, 128, 128, 255),
        };

        static List<(Action pose, Action snap)> shots; static float shotTime;

        static void NextSet()
        {
            try
            {
                int i = SessionState.GetInt(K + "Idx", -1) + 1;
                SessionState.SetInt(K + "Idx", i);
                if (i >= Outfits.Length) { Finish(Outfits.Length + " conjuntos"); return; }
                var set = Outfits[i];
                Log("---- conjunto de " + set[0]);
                var src = AvatarSource("TheBeast");
                var avatar = src != null ? PlaceAvatar(src) : null;
                Check(avatar != null, "The Beast en la escena");
                if (avatar == null) { Skip(); return; }
                var names = new List<string>();
                foreach (var g in set.Skip(1))
                {
                    var model = AssetDatabase.LoadAssetAtPath<GameObject>(Dir + "/TheBeast_Refit" + g + ".fbx");
                    string report = "";
                    var outfit = model ? OutfitInstaller.Install(avatar, model, true, true, out report) : null;
                    var r = outfit ? outfit.GetComponentInChildren<SkinnedMeshRenderer>(true) : null;
                    Check(r != null, g + (r ? " instalada (" + r.name + ")" : " sin instalar " + report));
                    names.Add(r ? r.name : "");
                }
                SessionState.SetString(K + "Name", set[0]);
                SessionState.SetString(K + "Parts", string.Join("|", names));
                SessionState.SetInt(K + "Verts", -1);
                AssetDatabase.SaveAssets();
                Directory.CreateDirectory(Dir + "/Escenas");
                EditorSceneManager.SaveScene(avatar.scene, Dir + "/Escenas/Conjunto_" + set[0] + ".unity");
                Step = 2;
                EditorApplication.EnterPlaymode();
            }
            catch (Exception e) { Log("EXCEPCION: " + e); SessionState.SetInt(K + "Fails", SessionState.GetInt(K + "Fails", 0) + 1); Skip(); }
        }

        /// <summary>The outfit on and in Play: pictures of it in five poses, and
        /// the same with each garment in one flat colour, where a garment coming
        /// out through another shows as an island (tools/refit/islands.py).</summary>
        static void SetShots()
        {
            garment = SessionState.GetString(K + "Name", "conjunto");
            var desc = UnityEngine.Object.FindObjectsOfType<Component>().FirstOrDefault(c => c != null && c.GetType().Name == "VRCAvatarDescriptor");
            Check(desc != null, "avatar en Play");
            if (desc == null) return;
            root = desc.transform; anim = root.GetComponent<Animator>();
            anim.enabled = false;
            var hips = anim.GetBoneTransform(HumanBodyBones.Hips);
            var all = root.GetComponentsInChildren<Renderer>(true);
            var parts = SessionState.GetString(K + "Parts", "").Split('|').Select(n => all.FirstOrDefault(r => r.name == n) as SkinnedMeshRenderer).ToArray();
            for (int k = 0; k < parts.Length; k++)
            {
                var r = parts[k];
                Check(r != null && r.enabled && r.gameObject.activeInHierarchy && r.bones.All(b => b && b.IsChildOf(hips) && !b.name.EndsWith("_OpenSew")),
                      "puesta y con los huesos del avatar: " + SessionState.GetString(K + "Parts", "").Split('|')[k]);
            }
            poseBones = new[] { HumanBodyBones.LeftUpperLeg, HumanBodyBones.RightUpperLeg, HumanBodyBones.LeftLowerLeg,
                                HumanBodyBones.RightLowerLeg, HumanBodyBones.LeftUpperArm, HumanBodyBones.RightUpperArm,
                                HumanBodyBones.LeftLowerArm, HumanBodyBones.RightLowerArm }.Select(anim.GetBoneTransform).ToArray();
            restLocal = poseBones.Select(b => b.localRotation).ToArray();
            downL = ArmDown(poseBones[4], poseBones[6]);
            downR = ArmDown(poseBones[5], poseBones[7]);

            var sh = ShaderUtil.CreateShaderAsset("Shader \"Hidden/OpenSewPlano\" { Properties { _C (\"C\", Vector) = (1,1,1,1) } SubShader { Pass { Cull Off ZWrite On ZTest LEqual CGPROGRAM\n#pragma vertex vert\n#pragma fragment frag\n#include \"UnityCG.cginc\"\nfloat4 _C;\nfloat4 vert(float4 v : POSITION) : SV_POSITION { return UnityObjectToClipPos(v); }\nfloat4 frag() : SV_Target { return _C; }\nENDCG } } }");
            Func<Color32, Material> flatMat = c => { var m = new Material(sh); m.SetVector("_C", new Vector4(c.r / 255f, c.g / 255f, c.b / 255f, 1f)); return m; };
            var drawn = all.Where(r => r.enabled && r.gameObject.activeInHierarchy).ToArray();
            var before = drawn.Select(r => r.sharedMaterials).ToArray();
            var white = flatMat(new Color32(255, 255, 255, 255));
            var flat = drawn.Select(r => { int k = Array.IndexOf(parts, r); var m = k >= 0 ? flatMat(Flat[k]) : white; return r.sharedMaterials.Select(_ => m).ToArray(); }).ToArray();
            Action<Material[][]> wear = ms => { for (int i = 0; i < drawn.Length; i++) { drawn[i].SetPropertyBlock(null); drawn[i].sharedMaterials = ms[i]; } };

            var poses = new (string, Action)[]
            {
                ("1_reposo", () => Pose(0.0, 0f)), ("2_paso_a", () => Pose(0.25, 0f)), ("3_paso_b", () => Pose(0.75, 0f)),
                ("4_brazos_arriba", () => Pose(-1, 70f)),
                ("5_sentado", () =>
                {
                    Pose(0.0, 0f);
                    Turn(poseBones[0], -85f, root.right); Turn(poseBones[1], -85f, root.right);
                    Turn(poseBones[2], 80f, root.right); Turn(poseBones[3], 80f, root.right);
                }),
            };
            shots = poses.Select(p => (p.Item2, (Action)(() =>
            {
                for (int yaw = 0; yaw < 360; yaw += 45)
                {
                    Snap(p.Item1 + "_" + yaw.ToString("000"), yaw);
                    wear(flat);
                    Snap(p.Item1 + "_" + yaw.ToString("000") + "_plano", yaw, true);
                    wear(before);
                }
            }))).ToList();
        }

        static float ArmDown(Transform upper, Transform lower)
        {
            var d = (lower.position - upper.position).normalized;
            float below = Mathf.Asin(Mathf.Clamp(-Vector3.Dot(d, Vector3.up), -1f, 1f)) * Mathf.Rad2Deg;
            return Mathf.Clamp(60f - below, 0f, 80f);
        }

        /// <summary>A hidden copy of the avatar's body with its original mesh (the
        /// one before Mesh Cutter) on the same bones, to measure cloth-to-skin
        /// distances where the skin under the garment was taken away.</summary>
        static SkinnedMeshRenderer BuildBodyProxy(SkinnedMeshRenderer body)
        {
            var spec = SessionState.GetString(K + "BodyMesh", "").Split('|');
            if (spec.Length < 2) return null;
            var mesh = AssetDatabase.LoadAllAssetsAtPath(spec[0]).OfType<Mesh>().FirstOrDefault(m => m.name == spec[1]);
            if (mesh == null) { Log("  no encuentro la malla " + spec[1] + " en " + spec[0]); return null; }
            var paths = SessionState.GetString(K + "BodyBones", "").Split('|');
            var bones = paths.Select(p => p == "" ? null : root.Find(p)).ToArray();
            int missing = bones.Count(b => b == null);
            if (missing > 0) Log("  " + missing + " de " + bones.Length + " huesos del cuerpo no están en Play (se usa la raíz)");
            for (int i = 0; i < bones.Length; i++) if (bones[i] == null) bones[i] = root;
            var where = root.Find(SessionState.GetString(K + "BodyPath", "")) ?? (body ? body.transform : root);
            var go = new GameObject("OpenSew_CuerpoEntero");
            go.transform.SetParent(where.parent, false);
            go.transform.localPosition = where.localPosition;
            go.transform.localRotation = where.localRotation;
            go.transform.localScale = where.localScale;
            var r = go.AddComponent<SkinnedMeshRenderer>();
            r.sharedMesh = mesh;
            r.bones = bones;
            r.rootBone = body && body.rootBone ? body.rootBone : bones.FirstOrDefault();
            r.forceRenderingOff = true;      // only baked, never drawn
            // the body's shape keys as the avatar has them (shrink keys already undone)
            if (body && body.sharedMesh)
                for (int k = 0; k < mesh.blendShapeCount; k++)
                {
                    int j = body.sharedMesh.GetBlendShapeIndex(mesh.GetBlendShapeName(k));
                    if (j >= 0) r.SetBlendShapeWeight(k, body.GetBlendShapeWeight(j));
                }
            return r;
        }

        static Vector3[] BakeWorld(SkinnedMeshRenderer r)
        {
            var m = new Mesh(); r.BakeMesh(m, true);
            var tr = r.transform;
            var w = m.vertices.Select(v => tr.TransformPoint(v)).ToArray();
            UnityEngine.Object.Destroy(m);
            return w;
        }

        /// <summary>The pose at time t of the walk (t &lt; 0: no walk), with the arms
        /// raised by up degrees from the rest pose (underbust) instead of lowered.</summary>
        static void Pose(double t, float up)
        {
            for (int i = 0; i < poseBones.Length; i++) poseBones[i].localRotation = restLocal[i];
            Vector3 right = root.right, fwd = root.forward;
            if (t >= 0)
            {
                // one stride a second; s > 0: left leg forward
                float s = Mathf.Sin((float)(t * 2.0 * Math.PI));
                Turn(poseBones[0], -30f * s, right);                       // thighs ±30°
                Turn(poseBones[1], 30f * s, right);
                Turn(poseBones[2], 10f + 30f * Mathf.Max(0f, s), right);   // knees bend on the swing
                Turn(poseBones[3], 10f + 30f * Mathf.Max(0f, -s), right);
                // arms down to the side, then swinging against the legs, elbows a little bent
                poseBones[4].rotation = Quaternion.AngleAxis(20f * s, right) * Quaternion.AngleAxis(downL, fwd) * poseBones[4].rotation;
                poseBones[5].rotation = Quaternion.AngleAxis(-20f * s, right) * Quaternion.AngleAxis(-downR, fwd) * poseBones[5].rotation;
                Turn(poseBones[6], -15f, right);
                Turn(poseBones[7], -15f, right);
            }
            else if (up > 0f)
            {
                poseBones[4].rotation = Quaternion.AngleAxis(-up, fwd) * poseBones[4].rotation;
                poseBones[5].rotation = Quaternion.AngleAxis(up, fwd) * poseBones[5].rotation;
            }
        }

        static void Turn(Transform b, float deg, Vector3 axis) => b.rotation = Quaternion.AngleAxis(deg, axis) * b.rotation;

        static void ResetWorst()
        {
            wTightGrowP98 = wTightGrowMax = wFar = wMove = wBodyMove = 0f; wStretchP99 = wStretchMax = 1f;
            wNaN = 0; samples = 0; wFarAt = wStretchAt = wTightAt = "";
        }

        static void Sample(string when)
        {
            var c = BakeWorld(cloth);
            var b = BakeWorld(bodyProxy);
            samples++;
            int nan = c.Count(p => float.IsNaN(p.x) || float.IsNaN(p.y) || float.IsNaN(p.z) || float.IsInfinity(p.x) || float.IsInfinity(p.y) || float.IsInfinity(p.z));
            wNaN = Math.Max(wNaN, nan);
            var grid = new Grid(b, bodyProxy.sharedMesh.triangles);
            var grow = new List<float>(tightCount); var lifted = new List<int>();
            float far = 0f, move = 0f, bmove = 0f;
            for (int i = 0; i < c.Length; i++)
            {
                float d = grid.Nearest(c[i]);
                if (d > far) far = d;
                if (dRest[i] <= 0.025f) { grow.Add(d - dRest[i]); if (d - dRest[i] > 0.03f) lifted.Add(i); }
                move = Mathf.Max(move, (c[i] - clothRest[i]).magnitude);
            }
            for (int i = 0; i < b.Length; i++) bmove = Mathf.Max(bmove, (b[i] - bodyRest[i]).magnitude);
            if (grow.Count > 0)
            {
                grow.Sort();
                float p98 = grow[(int)(0.98f * (grow.Count - 1))];
                if (p98 > wTightGrowP98 && lifted.Count > 0)
                {
                    // where: the bones the lifted vertices hang from most
                    var bw = cloth.sharedMesh.boneWeights; var bones = cloth.bones;
                    wTightAt = when + "; " + string.Join(", ", lifted.Where(i => i < bw.Length)
                        .GroupBy(i => bw[i].boneIndex0 < bones.Length && bones[bw[i].boneIndex0] ? bones[bw[i].boneIndex0].name : "?")
                        .OrderByDescending(g => g.Count()).Take(3).Select(g => g.Key + " " + g.Count()));
                    // the three worst: the cloth's bones against the skin's nearest
                    var bbw = bodyProxy.sharedMesh.boneWeights; var bb = bodyProxy.bones;
                    Func<BoneWeight, Transform[], string> two = (w, bs) =>
                        (w.boneIndex0 < bs.Length && bs[w.boneIndex0] ? bs[w.boneIndex0].name : "?") + " " + w.weight0.ToString("0.00") + "/"
                        + (w.boneIndex1 < bs.Length && bs[w.boneIndex1] ? bs[w.boneIndex1].name : "?") + " " + w.weight1.ToString("0.00");
                    foreach (int i in lifted.OrderByDescending(i => grid.Nearest(c[i]) - dRest[i]).Take(3))
                    {
                        int nb = 0; float nd = float.PositiveInfinity;
                        for (int j = 0; j < b.Length; j++) { float dd = (b[j] - c[i]).sqrMagnitude; if (dd < nd) { nd = dd; nb = j; } }
                        wTightAt += " | tela " + (i < bw.Length ? two(bw[i], bones) : "?") + " / piel " + (nb < bbw.Length ? two(bbw[nb], bb) : "?");
                    }
                }
                wTightGrowP98 = Mathf.Max(wTightGrowP98, grow[(int)(0.98f * (grow.Count - 1))]);
                wTightGrowMax = Mathf.Max(wTightGrowMax, grow[grow.Count - 1]);
            }
            if (far > wFar) { wFar = far; wFarAt = when; }
            var st = new float[edgeA.Length];
            for (int k = 0; k < st.Length; k++)
                // edges under 1 mm (stitching detail of the author's mesh) give huge ratios
                    // for a sub-millimetre move: left out
                    st[k] = edgeLen[k] > 1e-3f ? (c[edgeA[k]] - c[edgeB[k]]).magnitude / edgeLen[k] : 1f;
            Array.Sort(st);
            if (st.Length > 0)
            {
                wStretchP99 = Mathf.Max(wStretchP99, st[(int)(0.99f * (st.Length - 1))]);
                if (st[st.Length - 1] > wStretchMax) { wStretchMax = st[st.Length - 1]; wStretchAt = when; }
            }
            wMove = Mathf.Max(wMove, move); wBodyMove = Mathf.Max(wBodyMove, bmove);
        }

        static string Cm(float m) => (m * 100f).ToString("0.0") + " cm";

        static void ReportMove(string what)
        {
            Log("  -- " + what + " (" + samples + " muestras)");
            Check(wNaN == 0, "sin vértices NaN/infinito (" + wNaN + ")");
            Check(wBodyMove > 0.05f, "el esqueleto se mueve (cuerpo hasta " + Cm(wBodyMove) + ", prenda hasta " + Cm(wMove) + ")");
            // tight cloth follows the skin under it
            if (tightCount >= 20)
                Check(wTightGrowP98 <= 0.03f && wTightGrowMax <= 0.10f,
                      "la tela pegada sigue al cuerpo: " + tightCount + " vértices, se separan hasta " + Cm(wTightGrowP98)
                      + " (p98) y " + Cm(wTightGrowMax) + " (máx); límites 3 y 10 cm" + (wTightAt != "" ? " [" + wTightAt + "]" : ""));
            else Log("  --   menos de 20 vértices pegados al cuerpo: sin prueba de seguir a la piel");
            // nothing flies off
            float lim = Mathf.Max(0.20f, restMax + 0.10f);
            Check(wFar <= lim, "ningún vértice lejos del cuerpo: el más lejano a " + Cm(wFar) + " (" + wFarAt + "), límite " + Cm(lim)
                               + " (reposo " + Cm(restMax) + " + 10 cm, mínimo 20)");
            Check(wMove <= wBodyMove + 0.05f, "ningún vértice sale disparado: la prenda se mueve hasta " + Cm(wMove)
                                              + ", el cuerpo hasta " + Cm(wBodyMove) + " (+5 cm)");
            Check(wStretchMax <= 3.0f && wStretchP99 <= 1.6f,
                  "aristas sin estirarse de más: p99 " + wStretchP99.ToString("0.00") + "x, máx " + wStretchMax.ToString("0.00")
                  + "x (" + wStretchAt + "); límites 1,6x y 3x");
        }

        /// <summary>Uniform grid over the body's vertices for nearest-vertex
        /// distances (5 cm cells, searched outwards ring by ring).</summary>
        class Grid
        {
            const float Cell = 0.05f;
            readonly Dictionary<long, List<Vector3>> cells = new Dictionary<long, List<Vector3>>();
            static long Key(int x, int y, int z) => ((long)(x + 4096) << 26) | ((long)(y + 4096) << 13) | (long)(z + 4096);
            static int C(float v) => Mathf.FloorToInt(v / Cell);

            public Grid(Vector3[] pts, int[] tris = null)
            {
                foreach (var p in pts) Add(p);
                // points over each triangle too: on a big body with 2-3 cm
                // edges (The Beast) the nearest vertex jumps by centimetres
                // as the skin slides under the cloth, though the cloth stays on it
                if (tris != null)
                    for (int t = 0; t + 2 < tris.Length; t += 3)
                    {
                        Vector3 a = pts[tris[t]], b = pts[tris[t + 1]], c = pts[tris[t + 2]];
                        for (int i = 0; i <= 3; i++)
                            for (int j = 0; i + j <= 3; j++)
                            {
                                int k = 3 - i - j;
                                if (i == 3 || j == 3 || k == 3) continue;   // the corners are in already
                                Add((a * i + b * j + c * k) / 3f);
                            }
                    }
            }

            void Add(Vector3 p)
            {
                if (float.IsNaN(p.x) || float.IsInfinity(p.x) || float.IsNaN(p.y) || float.IsNaN(p.z)) return;
                long k = Key(C(p.x), C(p.y), C(p.z));
                if (!cells.TryGetValue(k, out var l)) cells[k] = l = new List<Vector3>();
                l.Add(p);
            }

            public float Nearest(Vector3 p)
            {
                if (float.IsNaN(p.x) || float.IsInfinity(p.x)) return float.PositiveInfinity;
                int cx = C(p.x), cy = C(p.y), cz = C(p.z);
                float bestSq = float.PositiveInfinity;
                for (int r = 0; r <= 40; r++)
                {
                    // a cell r rings away is at least (r - 1) cells from p
                    float near = Mathf.Max(0, r - 1) * Cell;
                    if (bestSq <= near * near) break;
                    // only the shell of the cube of rings r
                    for (int x = -r; x <= r; x++)
                    for (int y = -r; y <= r; y++)
                    {
                        bool side = Math.Abs(x) == r || Math.Abs(y) == r;
                        for (int z = -r; z <= r; z += side ? 1 : Math.Max(1, 2 * r))
                        {
                            if (!cells.TryGetValue(Key(cx + x, cy + y, cz + z), out var l)) continue;
                            foreach (var q in l) { float d = (q - p).sqrMagnitude; if (d < bestSq) bestSq = d; }
                        }
                    }
                }
                return Mathf.Sqrt(bestSq);
            }
        }

        static void Snap(string tag, float yaw, bool flat = false)
        {
            var dir = Path.Combine(Out, Sets ? "fase10_conjuntos" : "fase10"); Directory.CreateDirectory(dir);
            var hips = anim.GetBoneTransform(HumanBodyBones.Hips);
            var head = anim.GetBoneTransform(HumanBodyBones.Head);
            var center = Vector3.Lerp(hips.position, head.position, 0.25f);
            center.y = Mathf.Lerp(root.position.y, head.position.y + 0.15f, 0.5f);
            float h = head.position.y - root.position.y + 0.30f;
            var go = new GameObject("OpenSewCam10"); var cam = go.AddComponent<Camera>();
            cam.clearFlags = CameraClearFlags.SolidColor; cam.backgroundColor = new Color(0.32f, 0.33f, 0.36f); cam.fieldOfView = 30f;
            // flat: the colours come out exactly as the shader gives them
            if (flat) { cam.backgroundColor = Color.black; cam.allowHDR = false; cam.allowMSAA = false; }
            var rt = flat ? new RenderTexture(1024, 1536, 24, RenderTextureFormat.ARGB32, RenderTextureReadWrite.Linear) : new RenderTexture(768, 1152, 24);
            cam.targetTexture = rt;
            float dist = h * 0.5f / Mathf.Tan(15f * Mathf.Deg2Rad) * 1.15f;
            go.transform.position = center + Quaternion.AngleAxis(yaw, Vector3.up) * root.forward * dist;
            go.transform.LookAt(center);
            cam.Render(); RenderTexture.active = rt;
            var tex = new Texture2D(rt.width, rt.height, TextureFormat.RGB24, false);
            tex.ReadPixels(new Rect(0, 0, rt.width, rt.height), 0, 0); tex.Apply(); RenderTexture.active = null;
            File.WriteAllBytes(Path.Combine(dir, garment + "_" + tag + ".png"), tex.EncodeToPNG());
            UnityEngine.Object.DestroyImmediate(tex); UnityEngine.Object.DestroyImmediate(go); rt.Release();
        }
    }
}
