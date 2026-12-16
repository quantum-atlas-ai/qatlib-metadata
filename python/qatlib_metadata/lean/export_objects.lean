import Lean.DeclarationRange
import Lean.DocString
import Lean.PrettyPrinter
import Lean.Data.Json.FromToJson

import Lean.Util.FoldConsts
import Lean.Meta.Instances
import Lean.Structure

/-!
# Public objects and typed reference edges from existing compiled modules

The theorem registry remains unchanged. This read-only companion keeps references in
types, proof terms and definition bodies separate. Private payloads and opaque bodies
are never serialized. Parents describe their constructors and fields.
-/

open Lean System

unsafe def declarationRanges (part : ModuleData) : NameMap DeclarationRanges := Id.run do
  let some (_, entries) := part.entries.find? (fun (name, _) => name == declRangeExt.name)
    | return {}
  let ranges : Array (Name × DeclarationRanges) := unsafeCast entries
  return ranges.foldl (fun ranges (name, range) => ranges.insert name range) {}

def rangeJson (range : DeclarationRange) : Json :=
  let position (pos : Position) (charUtf16 : Nat) := Json.mkObj [
    ("line", toJson pos.line), ("column", toJson pos.column),
    ("char_utf16", toJson charUtf16)]
  Json.mkObj [
    ("start", position range.pos range.charUtf16),
    ("end", position range.endPos range.endCharUtf16)]

def moduleNameOfSource (source : FilePath) : Name :=
  source.withExtension "" |>.components.foldl Name.mkStr Name.anonymous


def publicReferences (e : Expr) : Array String :=
  ((e.getUsedConstants.filter fun n => !n.isInternalDetail && !isPrivateName n).map
    (fun (name : Name) => name.toString)).qsort (· < ·)

def declarationKind (env : Environment) (c : ConstantInfo) : Option String :=
  if Lean.Meta.isInstanceCore env c.name then some "instance"
  else match c with
  | .thmInfo _ => some "theorem"
  | .opaqueInfo _ => some "opaque"
  | .inductInfo _ =>
    if Lean.isClass env c.name then some "class"
    else if Lean.isStructure env c.name then some "structure"
    else some "inductive"
  | .defnInfo d =>
    match d.hints with
    | .abbrev => some "abbrev"
    | _ => some "def"
  | _ => none

unsafe def exportObjects (out : IO.FS.Stream) (env : Environment) (root : FilePath) (source : String) : IO Unit := do
  let sourcePath := FilePath.mk source
  let moduleName := moduleNameOfSource sourcePath
  let base := root / sourcePath.withExtension "olean"
  let parts ← readModuleDataParts #[base, OLeanLevel.adjustFileName base .server,
    OLeanLevel.adjustFileName base .private]
  let #[(publicPart, _), (serverPart, _), (privatePart, _)] := parts
    | throw (IO.userError s!"missing module parts for {source}")
  let publicNames := publicPart.constNames.foldl (fun (names : NameSet) n => names.insert n) {}
  let rangedNames := declarationRanges serverPart
  let mut count := 0
  for c in privatePart.constants do
    let n := c.name
    unless publicNames.contains n && !n.isInternalDetail && !isPrivateName n do continue
    let some ranges := rangedNames.find? n | continue
    let some kind := declarationKind env c | continue
    let type ← PrettyPrinter.ppExprLegacy env {} {} {} c.type
    let note ← Lean.findDocString? env n (includeBuiltin := false)
    let (body, proof) := match c with
      | .thmInfo v => (Json.null, toJson (publicReferences v.value))
      | .defnInfo v => (toJson (publicReferences v.value), Json.null)
      | _ => (Json.null, Json.null)
    let ctors := match c with
      | .inductInfo v => (v.ctors.filter fun ctor => publicNames.contains ctor && !isPrivateName ctor).map (fun (name : Name) => name.toString)
      | _ => []
    let fields := if Lean.isStructure env n then (getStructureFields env n).map (fun (name : Name) => name.toString) else #[]
    out.putStrLn (Json.mkObj [
      ("kind", "declaration"), ("declaration_kind", toJson kind),
      ("file", toJson source), ("module", toJson moduleName.toString),
      ("fqn", toJson n.toString), ("type", toJson type.pretty), ("note", toJson note),
      ("range", rangeJson ranges.range), ("selection_range", rangeJson ranges.selectionRange),
      ("type_refs", toJson (publicReferences c.type)), ("value_refs", body), ("proof_refs", proof),
      ("constructors", toJson ctors), ("fields", toJson fields)]).compress
    count := count + 1
  out.putStrLn (Json.mkObj [
    ("kind", "module"), ("module", toJson moduleName.toString),
    ("file", toJson source), ("declarations", toJson count)]).compress

unsafe def main (args : List String) : IO Unit := do
  match args with
  | root :: sources =>
    let out ← IO.getStdout
    enableInitializersExecution
    let imports := sources.toArray.map fun source => { module := moduleNameOfSource (FilePath.mk source) }
    let env ← importModules imports {} (loadExts := true)
    for source in sources do
      exportObjects out env (FilePath.mk root) source
  | _ => throw (IO.userError "expected an artifact directory and Qatlib source paths")
