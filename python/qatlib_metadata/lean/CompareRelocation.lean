import Lean.Environment
import Lean.Data.Json
import Lean.Util.FoldConsts
import Lean.PrivateName
import Lean.Util.InstantiateLevelParams

open Lean
abbrev Relocation := Std.HashMap Name Name

/-- Restrict changes to compiler-injected module contexts. Ordinary namespace
components and user declaration names are copied literally. -/
def remap (moves : Relocation) (n : Name) : Name := Id.run do
  let mut result := Name.anonymous
  let mut inScope := false
  let mut frag := Name.anonymous
  let mut aux : Option (String × String) := none
  for piece in n.components do
    match piece with
    | .str _ s =>
      if s == "_private" || s == "_@" then
        result := (result ++ frag).str s
        inScope := true
        frag := .anonymous
      else if inScope then
        frag := frag.str s
      else
        let mut text := s
        if aux.isNone && s.startsWith "_aux_" then
          let src := moves.getD Name.anonymous Name.anonymous
          if let some dest := moves[src]? then
            aux := some (src.toString.replace "." "_",dest.toString.replace "." "_")
        if let some (x,y) := aux then
          if s.startsWith ("_aux_" ++ x ++ "___") then
            text := "_aux_" ++ y ++ (s.drop (5+x.length)).toString
            text := text.replace ("_private_" ++ x ++ "_0_") ("_private_" ++ y ++ "_0_")
        result := result.str text
    | .num _ v =>
      if inScope then
        let dest := moves.getD frag frag
        if dest != frag then
          aux := some (frag.toString.replace "." "_",dest.toString.replace "." "_")
        result := result ++ dest
        frag := .anonymous
        inScope := false
      result := result.num v
    | .anonymous => pure ()
  return result ++ frag

partial def quotedName? (e : Expr) : Option Name := do
  if e.isConstOf `Lean.Name.anonymous then return .anonymous
  let .app (.app f parent) leaf := e | none
  if f.isConstOf `Lean.Name.mkStr || f.isConstOf `Lean.Name.str then
    let .lit (.strVal part) := leaf | none
    return Name.str (← quotedName? parent) part
  if f.isConstOf `Lean.Name.mkNum || f.isConstOf `Lean.Name.num then
    let n ← match leaf with
      | .app (.app (.app (.const nm _) (.const ty _)) k) (.app (.const inst _) j) =>
        if nm == `OfNat.ofNat && ty == `Nat && inst == `instOfNatNat && k == j then k.rawNatLit? else none
      | _ => leaf.rawNatLit?
    return Name.num (← quotedName? parent) n
  none

def sameGeneratedName (moves : Relocation) (a b : Expr) : Bool := Id.run do
  let some x := quotedName? a | return false
  let some y := quotedName? b | return false
  return x != y && remap moves x == y

/-- Binder labels carry source names. Preserve binder info and the full domain. -/
partial def same (moves : Relocation) (a b : Expr) : Bool :=
  if a.equal b then true else
  match a,b with
  | .const n us, .const m vs => remap moves n == m && us == vs
  | .lam _ d e i, .lam _ f g j | .forallE _ d e i, .forallE _ f g j =>
    i == j && same moves d f && same moves e g
  | .app f x, .app g y => (same moves f g && same moves x y) || sameGeneratedName moves a b
  | .proj n i x, .proj m j y => remap moves n == m && i == j && same moves x y
  | .letE _ t v e i, .letE _ u w f j =>
    i == j && same moves t u && same moves v w && same moves e f
  | .mdata x e, .mdata y f => x.erase `_recAppPos == y.erase `_recAppPos && same moves e f
  | _, _ => false

def kind : ConstantInfo → String
  | .axiomInfo _ => "axiom"
  | .defnInfo _ => "definition"
  | .thmInfo _ => "theorem"
  | .opaqueInfo _ => "opaque"
  | .quotInfo _ => "quotient"
  | .inductInfo _ => "inductive"
  | .ctorInfo _ => "constructor"
  | .recInfo _ => "recursor"

def alignLevels (d t : ConstantInfo) (e : Expr) : Expr :=
  if d.levelParams == t.levelParams then e
  else e.instantiateLevelParams d.levelParams (t.levelParams.map Level.param)

def levelKeys (d : ConstantInfo) : List Name := d.levelParams.map Name.eraseMacroScopes

def payload (m : Relocation) (a b : ConstantInfo) : Bool :=
  let eqv (x y : Expr) := same m (alignLevels a b x) y
  let mapped := remap m
  let names := List.map mapped
  match a,b with
  | .axiomInfo x, .axiomInfo y => x.isUnsafe == y.isUnsafe
  | .defnInfo x, .defnInfo y =>
    x.safety == y.safety && x.hints == y.hints && names x.all == y.all && eqv x.value y.value
  | .thmInfo x, .thmInfo y =>
    names x.all == y.all
  | .opaqueInfo x, .opaqueInfo y =>
    x.isUnsafe == y.isUnsafe && names x.all == y.all && eqv x.value y.value
  | .inductInfo x, .inductInfo y =>
    x.numParams == y.numParams && x.numIndices == y.numIndices && x.numNested == y.numNested &&
    x.isRec == y.isRec && x.isUnsafe == y.isUnsafe && x.isReflexive == y.isReflexive &&
    names x.all == y.all && names x.ctors == y.ctors
  | .ctorInfo x, .ctorInfo y =>
    x.isUnsafe == y.isUnsafe && x.numParams == y.numParams && x.numFields == y.numFields &&
    x.cidx == y.cidx && mapped x.induct == y.induct
  | .recInfo x, .recInfo y =>
    x.k == y.k && x.isUnsafe == y.isUnsafe && names x.all == y.all && x.numMotives == y.numMotives &&
    x.numParams == y.numParams && x.numIndices == y.numIndices && x.numMinors == y.numMinors &&
    x.rules.length == y.rules.length && (x.rules.zip y.rules).all (fun (u,v) =>
        mapped u.ctor == v.ctor && u.nfields == v.nfields && eqv u.rhs v.rhs)
  | .quotInfo x, .quotInfo y => x.kind == y.kind
  | _,_ => false

def getLevels (p : String) : IO (Array ModuleData) := do
  let parts ← readModuleDataParts (#[p,p++".server",p++".private"].map System.FilePath.mk)
  unless parts.size == 3 && parts.all (·.1.isModule) do throw (IO.userError s!"missing levels {p}")
  return parts.map (·.1)

def entries (a : ModuleData) : List (String × Nat) :=
  (a.entries.toList.map (fun p => (p.1.toString,p.2.size))).mergeSort (fun a b => a.1 < b.1)

/-- Compiled IR symbols are recorded separately. They are generated after
elaboration, and are not kernel declarations or theorem evidence. -/
def compilerEntry (k : String) : Bool :=
  ["Lean.Compiler.LCNF.impureSigExt", "Lean.Compiler.LCNF.monoExt", "Lean.IR.declMapExt",
   "_private.Lean.Compiler.MetaAttr.0.Lean.declMetaExt"].contains k

def semanticEntries (l : ModuleData) := (entries l).filter (fun k => !compilerEntry k.1)

def diffLevel (moves privateMap : Relocation) (l r : ModuleData) (lvl : Nat) : Array String := Id.run do
  let mut issues := #[]
  let imports := l.imports.map fun i => {i with module := moves.getD i.module i.module}
  if imports != r.imports then issues := issues.push s!"{lvl}:imports"
  if l.constNames != l.constants.map (·.name) || r.constNames != r.constants.map (·.name) then
    issues := issues.push s!"{lvl}:malformed"
  if l.constants.size != r.constants.size then issues := issues.push s!"{lvl}:count"
  if semanticEntries l != semanticEntries r then issues := issues.push s!"{lvl}:extensions"
  let mut lookup : Std.HashMap Name ConstantInfo := {}
  for d in r.constants do lookup := lookup.insert d.name d
  for d in l.constants do
    let n := remap privateMap d.name
    let some target := lookup[n]? | issues := issues.push s!"{lvl}:missing {n}"; continue
    lookup := lookup.erase n
    if levelKeys d != levelKeys target || !same privateMap (alignLevels d target d.type) target.type then
      issues := issues.push s!"{lvl}:type {n}"
    if !payload privateMap d target then issues := issues.push s!"{lvl}:{kind d} {n}"
  if !lookup.isEmpty then issues := issues.push s!"{lvl}:unexpected {lookup.size}"
  return issues

def main (args : List String) : IO UInt32 := do
  let [pairs,table] := args | throw (IO.userError "expected pairs.tsv and moves.tsv")
  let mut moves : Relocation := {}
  let mut privateMap : Relocation := {}
  for row in ((← IO.FS.readFile table).splitOn "\n").drop 1 do
    if row.isEmpty then continue
    let [a,b] := row.splitOn "\t" | throw (IO.userError "invalid mapping")
    moves := moves.insert a.toName b.toName
    privateMap := privateMap.insert a.toName b.toName
  let mut good := true
  for line in (← IO.FS.readFile pairs).splitOn "\n" do
    if line.isEmpty then continue
    let [m,n,a,b] := line.splitOn "\t" | throw (IO.userError "invalid comparison")
    unless moves.getD m.toName m.toName == n.toName do throw (IO.userError s!"wrong relocation {m}")
    privateMap := privateMap.insert Name.anonymous m.toName
    let left ← getLevels a
    let right ← getLevels b
    let mut issues := #[]
    for level in [:3] do
      issues := issues ++ diffLevel moves privateMap left[level]! right[level]! level
    let mut codeDelta := #[]
    for i in [:3] do
      let l := left[i]!
      let r := right[i]!
      if l.extraConstNames.map (remap privateMap) != r.extraConstNames || entries l != entries r then
        codeDelta := codeDelta.push (i,l.extraConstNames.size,r.extraConstNames.size)
    let complete := left[2]!
    let count := fun k => (complete.constants.filter (fun ci => kind ci == k)).size
    let priv := (complete.constants.filter (fun ci => isPrivateName ci.name)).size
    let ext := entries complete
    let instances := (ext.filter (fun p => p.1 == "Lean.Meta.instanceExtension")).map (·.2) |>.sum
    let extJson := if (← IO.getEnv "REPORT_EXTENSIONS").isSome then toJson ext else Json.null
    let summary := Json.mkObj [("old",toJson m),("new",toJson n),("constants",toJson complete.constants.size),
      ("public",toJson (complete.constants.size - priv)),("private",toJson priv),("instances",toJson instances),
      ("definitions",toJson (count "definition")),("opaque",toJson (count "opaque")),
      ("axiom",toJson (count "axiom")),("inductive",toJson (count "inductive")),
      ("constructor",toJson (count "constructor")),("quotient",toJson (count "quotient")),
      ("recursor",toJson (count "recursor")),("theorem",toJson (count "theorem")),
      ("extensions",extJson),("codegen",toJson codeDelta),("mismatches",toJson (issues.extract 0 32))]
    IO.println summary.compress
    if !issues.isEmpty then good := false
  return if good then 0 else 1
