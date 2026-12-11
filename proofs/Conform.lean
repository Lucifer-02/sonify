import Sonify

/-!
Runs the proven models on input from `conform.py`, so their behaviour can be
compared with the real Python code. One case per input line.
-/
open Sonify Sonify.Python

def codes (s : List Char) : String := " ".intercalate (s.map fun c => toString c.toNat)

/-- A stand-in translator that turns CJK punctuation into ASCII. -/
def toAscii (s : List Char) : List Char :=
  s.map fun c =>
    if cjkSentenceMarks.contains c then '.' else if cjkMarks.contains c then ',' else c

/-- Input `C limit code...`; the text is stripped as Python does. -/
def runChunk (limit : Nat) (text : List Char) : String :=
  let stripped := ((text.dropWhile pySpace).reverse.dropWhile pySpace).reverse
  match pySplit limit stripped with
  | none => "ERR"
  | some cs =>
    "OK" ++ "".intercalate (cs.map fun c => s!";{codes c.text}|{codes c.sep}") ++
      s!"={codes (rejoin toAscii cs)}"

open Orchestration

def parseEvent (s : String) : Option Event :=
  match s.splitOn ":" with
  | ["toggle"] => some .toggle
  | ["fail"] => some .toggleStartFails
  | ["stop"] => some .stop
  | ["shutdown"] => some .shutdown
  | ["advance", n] => n.toNat?.map .advance
  | ["finish", n] => n.toNat?.map .finish
  | _ => none

def showSys (s : Sys) : String :=
  let cur := match s.cur with | none => "-" | some j => toString j
  let workers := s.workers.reverse.map fun w =>
    let phase := match w.phase with
      | .extract => "extract" | .translate => "translate"
      | .synth => "synth" | .play => "play"
    s!"{w.id},{phase},{if w.cancelled then 1 else 0}"
  let st := match s.st with
    | .idle => "idle" | .extracting => "extracting" | .translating => "translating"
    | .synthesizing => "synthesizing" | .playing => "playing"
    | .cancelling => "cancelling"
  s!"{st} {cur} [{";".intercalate workers}]"

/-- Input `O event...`; output is the controller after every event. -/
def runEvents (events : List String) : String := Id.run do
  let mut s : Sys := {}
  let mut out : Array String := #[]
  for name in events do
    match (parseEvent name).bind (step s) with
    | none => return "RAISED"
    | some s' =>
      s := s'
      out := out.push (showSys s)
  return " / ".intercalate out.toList

def answer (line : String) : String :=
  match (line.trimAscii.toString.splitOn " ").filter (· != "") with
  | "C" :: limit :: rest =>
    match limit.toNat?, rest.mapM String.toNat? with
    | some n, some cs => runChunk n (cs.map Char.ofNat)
    | _, _ => "BAD"
  | "O" :: events => runEvents events
  | _ => "BAD"

partial def main : IO Unit := do
  let stdin ← IO.getStdin
  let stdout ← IO.getStdout
  let rec loop : IO Unit := do
    let line ← stdin.getLine
    if line.isEmpty then return
    stdout.putStrLn (answer line)
    loop
  loop
