import Lean.DeclarationRange
import Lean.DocString
import Lean.PrettyPrinter
import Lean.Data.Json.FromToJson

/-!
# Public theorem index export

Read only previously compiled module artifacts. Public visibility comes from
`publicPart.constNames`; an exact server declaration range is also required.
Requested modules are imported together in a bounded batch to pretty-print
all elaborated theorem types in the fixed environment. No source-text matching is used.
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

unsafe def exportTheorems (out : IO.FS.Stream) (env : Environment) (root : FilePath) (source : String) : IO Unit := do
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
    if let .thmInfo thm := c then
      if publicNames.contains thm.name && rangedNames.contains thm.name &&
          !thm.name.isInternalDetail && !isPrivateName thm.name then
        let some ranges := rangedNames.find? thm.name
          | throw (IO.userError s!"missing declaration range for {thm.name}")
        let type ← PrettyPrinter.ppExprLegacy env {} {} {} thm.type
        let note ← Lean.findDocString? env thm.name (includeBuiltin := false)
        out.putStrLn (Json.mkObj [
          ("kind", "declaration"), ("module", toJson moduleName.toString),
          ("file", toJson source), ("fqn", toJson thm.name.toString),
          ("type", toJson type.pretty), ("note", toJson note), ("range", rangeJson ranges.range),
          ("selection_range", rangeJson ranges.selectionRange)]).compress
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
      exportTheorems out env (FilePath.mk root) source
  | _ => throw (IO.userError "expected an artifact directory and Qatlib source paths")
