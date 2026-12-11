import Sonify.Chunking

/-!
The concrete rules of `translator.py`: where it may cut, which cut it prefers
and how translated chunks are joined again.
-/

namespace Sonify.Python

open Chunking

/-- Characters for which Python's `str.isspace` is true. -/
def pySpace (c : Char) : Bool :=
  let n := c.toNat
  (9 ≤ n && n ≤ 13) || (28 ≤ n && n ≤ 32) || (8192 ≤ n && n ≤ 8202) ||
    [133, 160, 5760, 8232, 8233, 8239, 8287, 12288].contains n

def utf8 (c : Char) : Nat := c.utf8Size

def cjkSentenceMarks : List Char := ['。', '！', '？', '｡']
def cjkMarks : List Char := cjkSentenceMarks ++ ['，', '、', '；', '､']
def closers : List Char :=
  ['」', '』', '”', '’', '）', '】', '》', '〉', '｣', ')', ']']
def quotes : List Char := ['"', '\'']
def noCutBefore : List Char := cjkMarks ++ closers ++ quotes

/-- `_cjk_mark`: the mark allowing an unspaced cut before index `i`. -/
def cjkMark (s : List Char) (i : Nat) : Option Char :=
  match s[i]? with
  | none => none
  | some next =>
    if noCutBefore.contains next || pySpace next then none
    else (((s.take i).reverse.dropWhile closers.contains).head?).filter cjkMarks.contains

def pyBreak (s : List Char) (i : Nat) : Bool :=
  isBoundary pySpace s i || (cjkMark s i).isSome

/-- `_PARAGRAPH_BREAK`: `\r?\n[ \t]*\r?\n`. -/
def paragraphBreak (s : List Char) : Bool :=
  let newline : List Char → Option (List Char)
    | '\r' :: '\n' :: t => some t
    | '\n' :: t => some t
    | _ => none
  match newline s with
  | none => false
  | some t => (newline (t.dropWhile fun c => c == ' ' || c == '\t')).isSome

def abbreviations : List String :=
  ["mr", "mrs", "ms", "dr", "prof", "ts", "ths", "tp", "q", "e.g", "i.e"]

def sentenceEnd (s : List Char) (i : Nat) : Bool :=
  match s[i - 1]? with
  | none => false
  | some c =>
    let window := (s.take i).drop (i - 20)
    let word := (window.reverse.takeWhile fun c => !pySpace c).reverse
    let word := (word.map Char.toLower).reverse.dropWhile (· == '.') |>.reverse
    ".!?。！？".toList.contains c && !abbreviations.contains (String.ofList word)

/-- The Python preference: paragraph, then sentence, then word boundary. -/
def pyPick (limit : Nat) (s : List Char) (l : List Nat) : Nat :=
  let late := l.filter fun i => decide (limit / 2 ≤ size utf8 (s.take i))
  let paragraphs := late.filter fun i => paragraphBreak (s.drop i)
  let sentences := late.filter fun i =>
    (isBoundary pySpace s i && sentenceEnd s i) ||
      (cjkMark s i).any cjkSentenceMarks.contains
  ((paragraphs.getLast?.or sentences.getLast?).or l.getLast?).getD 0

def pySplit (limit : Nat) (s : List Char) : Option (List (Chunk Char)) :=
  split pySpace pyBreak utf8 limit (pyPick limit) s

/-- `_with_separator` for a chunk that is followed by another one. -/
def withSeparator (translated sep : List Char) : List Char :=
  if !sep.isEmpty then translated ++ sep
  else if translated.getLast?.any pySpace ||
      ((translated.reverse.dropWhile (closers ++ quotes).contains).head?).any
        cjkMarks.contains then translated
  else translated ++ [' ']

def rejoin (translate : List Char → List Char) : List (Chunk Char) → List Char
  | [] => []
  | [c] => translate c.text ++ c.sep
  | c :: d :: cs => withSeparator (translate c.text) c.sep ++ rejoin translate (d :: cs)

/-- The theorems about `split` apply to the real preference order. -/
theorem pyPick_picks (limit : Nat) : Picks (pyPick limit) := by
  intro s l hl
  unfold pyPick
  simp only [List.getLast?_eq_some_getLast hl, Option.or_some, Option.getD_some]
  generalize hlate : l.filter _ = late
  have hlate' : ∀ x ∈ late, x ∈ l := by
    intro x hx
    rw [← hlate] at hx
    exact (List.mem_filter.mp hx).1
  have sub : ∀ (p : Nat → Bool) a, (late.filter p).getLast? = some a → a ∈ l :=
    fun p a ha => hlate' a (List.mem_filter.mp (List.mem_of_getLast? ha)).1
  cases hp : (late.filter fun i => paragraphBreak (s.drop i)).getLast? with
  | some a => simpa using sub _ a hp
  | none =>
    cases hs : (late.filter fun i => (isBoundary pySpace s i && sentenceEnd s i) ||
        (cjkMark s i).any cjkSentenceMarks.contains).getLast? with
    | some a => simpa using sub _ a hs
    | none => simp

/-- Text with spaces still splits whenever every word fits. -/
theorem py_split_words (limit : Nat) (s : List Char)
    (h : ShortWords pySpace utf8 limit s) : (pySplit limit s).isSome = true :=
  split_succeeds (pyPick_picks limit) (fun _ _ hb => by simp [pyBreak, hb]) s h

/-- Unspaced text made of phrases, each ending in a CJK mark. -/
def phrases (ps : List (List Char × Char)) : List Char :=
  ps.flatMap fun p => p.1 ++ [p.2]

def Phrase (limit : Nat) (p : List Char × Char) : Prop :=
  p.1 ≠ [] ∧ (∀ c ∈ p.1, pySpace c = false ∧ c ∉ noCutBefore) ∧
    p.2 ∈ cjkMarks ∧ size utf8 (p.1 ++ [p.2]) ≤ limit

theorem mark_plain : ∀ c ∈ cjkMarks, pySpace c = false ∧ c ∉ closers := by decide

theorem phrases_chars {limit : Nat} {ps : List (List Char × Char)}
    (h : ∀ p ∈ ps, Phrase limit p) :
    ∀ c ∈ phrases ps, pySpace c = false ∧ c ∉ closers := by
  intro c hc
  obtain ⟨p, hp, hc⟩ := List.mem_flatMap.mp hc
  obtain ⟨_, hbody, hmark, _⟩ := h p hp
  rcases List.mem_append.mp hc with hc | hc
  · have := hbody c hc
    exact ⟨this.1, fun hcl => this.2 (by simp [noCutBefore, hcl])⟩
  · rw [List.mem_singleton.mp hc]
    exact mark_plain _ hmark

/-- Cutting right after a mark leaves whole phrases. -/
theorem drop_after_mark {limit : Nat} (ps : List (List Char × Char))
    (h : ∀ p ∈ ps, Phrase limit p) :
    ∀ i m, 0 < i → (phrases ps)[i - 1]? = some m → m ∈ cjkMarks →
      ∃ qs, (phrases ps).drop i = phrases qs ∧ ∀ q ∈ qs, Phrase limit q := by
  induction ps with
  | nil => simp [phrases]
  | cons p rest ih =>
    intro i m hi hm hmark
    obtain ⟨_, hbody, _, _⟩ := h p List.mem_cons_self
    have hrest : ∀ q ∈ rest, Phrase limit q := fun q hq => h q (List.mem_cons_of_mem _ hq)
    have e : phrases (p :: rest) = (p.1 ++ [p.2]) ++ phrases rest := by simp [phrases]
    have len : (p.1 ++ [p.2]).length = p.1.length + 1 := by simp
    rw [e] at hm ⊢
    by_cases hin : i ≤ p.1.length
    · rw [List.getElem?_append_left (by omega), List.getElem?_append_left (by omega)] at hm
      exact absurd (by simp [noCutBefore, hmark]) (hbody m (List.mem_of_getElem? hm)).2
    by_cases heq : i = p.1.length + 1
    · exact ⟨rest, by rw [heq, ← len]; simp, hrest⟩
    rw [List.getElem?_append_right (by omega), len] at hm
    have : i - 1 - (p.1.length + 1) = i - (p.1.length + 1) - 1 := by omega
    rw [this] at hm
    obtain ⟨qs, hqs, hq⟩ := ih hrest (i - (p.1.length + 1)) m (by omega) hm hmark
    refine ⟨qs, ?_, hq⟩
    rw [List.drop_append, List.drop_eq_nil_of_le (by omega), len, List.nil_append]
    exact hqs

/-- The fix: unspaced Chinese or Japanese always splits when every phrase fits. -/
theorem py_split_cjk (limit : Nat) (ps : List (List Char × Char))
    (h : ∀ p ∈ ps, Phrase limit p) : (pySplit limit (phrases ps)).isSome = true := by
  refine split_succeeds_of (pyPick_picks limit)
    (fun s => ∃ ps, s = phrases ps ∧ ∀ p ∈ ps, Phrase limit p) ?_ ?_ _ ⟨ps, rfl, h⟩
  · rintro s ⟨ps, rfl, h⟩
    cases ps with
    | nil => exact .inl (by simp [phrases, size])
    | cons p rest =>
      obtain ⟨_, _, hmark, hfit⟩ := h p List.mem_cons_self
      have e : phrases (p :: rest) = (p.1 ++ [p.2]) ++ phrases rest := by simp [phrases]
      cases rest with
      | nil => exact .inl (by simpa [phrases] using hfit)
      | cons q rest =>
        right
        obtain ⟨hne, hbody, _, _⟩ := h q (by simp)
        obtain ⟨c, body, hq⟩ := List.exists_cons_of_ne_nil hne
        have hc := hbody c (by simp [hq])
        have len : (p.1 ++ [p.2]).length = p.1.length + 1 := by simp
        have next : (phrases (p :: q :: rest))[p.1.length + 1]? = some c := by
          rw [e, List.getElem?_append_right (by omega), len]
          simp [phrases, hq]
        have front : (phrases (p :: q :: rest)).take (p.1.length + 1) = p.1 ++ [p.2] := by
          rw [e, ← len, List.take_left]
        refine ⟨p.1.length + 1, candidates_intro (by omega) ?_ ?_ (by rw [front]; exact hfit)⟩
        · exact (List.getElem?_eq_some_iff.mp next).1
        · have hmc : cjkMarks.contains p.2 = true := by simpa using hmark
          have hnc : closers.contains p.2 = false := by simpa using (mark_plain _ hmark).2
          have hcc : noCutBefore.contains c = false := by simpa using hc.2
          have : cjkMark (phrases (p :: q :: rest)) (p.1.length + 1) = some p.2 := by
            unfold cjkMark
            rw [next, front]
            simp only [hcc, hc.1, Bool.or_self, Bool.false_eq_true, ite_false,
              List.reverse_append, List.reverse_cons, List.reverse_nil, List.nil_append,
              List.cons_append, List.dropWhile_cons, hnc, List.head?_cons,
              Option.filter_some, hmc, ite_true]
          simp [pyBreak, this]
  · rintro s i ⟨ps, rfl, h⟩ hi
    obtain ⟨hpos, hlt, hbr, _⟩ := mem_candidates hi
    have chars := phrases_chars h
    have hspace : isBoundary pySpace (phrases ps) i = false := by
      unfold isBoundary
      split
      · rename_i b _ hb
        simp [(chars b (List.mem_of_getElem? hb)).1]
      · rfl
    simp only [pyBreak, hspace, Bool.false_or] at hbr
    obtain ⟨m, hm⟩ := Option.isSome_iff_exists.mp hbr
    unfold cjkMark at hm
    split at hm
    · simp at hm
    split at hm
    · simp at hm
    rw [Option.filter_eq_some_iff] at hm
    obtain ⟨hhead, hmark⟩ := hm
    have noclose : (((phrases ps).take i).reverse.dropWhile closers.contains) =
        ((phrases ps).take i).reverse := by
      cases hr : ((phrases ps).take i).reverse with
      | nil => rfl
      | cons a l =>
        have ha : a ∈ phrases ps := by
          have : a ∈ ((phrases ps).take i).reverse := by simp [hr]
          exact List.mem_of_mem_take (List.mem_reverse.mp this)
        have hnc : closers.contains a = false := by simpa using (chars a ha).2
        rw [List.dropWhile_cons, hnc]
        simp
    rw [noclose, List.head?_reverse, List.getLast?_take] at hhead
    have hlast : (phrases ps)[i - 1]? = some m := by
      have hne : i ≠ 0 := by omega
      have hin : i - 1 < (phrases ps).length := by omega
      simpa [hne, List.getElem?_eq_getElem hin] using hhead
    obtain ⟨qs, hqs, hq⟩ := drop_after_mark ps h i m hpos hlast (by simpa using hmark)
    refine ⟨qs, ?_, hq⟩
    rw [hqs]
    cases hc : phrases qs with
    | nil => rfl
    | cons a l =>
      have := (phrases_chars hq a (by simp [hc])).1
      simp [this]

/-- What remains unsupported: a long run with neither spaces nor CJK marks. -/
theorem py_split_rejects (limit : Nat) (s : List Char)
    (hs : ∀ c ∈ s, pySpace c = false ∧ c ∉ cjkMarks)
    (hbig : limit < size utf8 s) : pySplit limit s = none := by
  refine split_rejects_uncuttable s (fun i => ?_) hbig
  have hspace : isBoundary pySpace s i = false := by
    unfold isBoundary
    split
    · rename_i b _ hb
      simp [(hs b (List.mem_of_getElem? hb)).1]
    · rfl
  have hmark : cjkMark s i = none := by
    unfold cjkMark
    split
    · rfl
    split
    · rfl
    rw [Option.filter_eq_none_iff]
    intro a ha
    have : a ∈ s := by
      have h1 := List.mem_of_mem_head? ha
      have h2 := (List.dropWhile_sublist _).mem h1
      exact List.mem_of_mem_take (List.mem_reverse.mp h2)
    simpa using (hs a this).2
  simp [pyBreak, hspace, hmark]

/-- Every unspaced cut ends in a CJK mark, possibly followed by closers. -/
def CutsAreMarked (cs : List (Chunk Char)) : Prop :=
  ∀ c ∈ cs.dropLast, c.sep = [] → withSeparator c.text c.sep = c.text

theorem split_cuts_marked (limit : Nat) (s : List Char) :
    ∀ cs, pySplit limit s = some cs → CutsAreMarked cs := by
  unfold pySplit
  induction s using split.induct pySpace pyBreak utf8 limit (pyPick limit) with
  | case1 s he =>
    intro cs h
    rw [split] at h
    simp [he] at h
    subst h
    simp [CutsAreMarked]
  | case2 s he hfit =>
    intro cs h
    rw [split] at h
    simp [he, hfit] at h
    subst h
    simp [CutsAreMarked]
  | case3 s he hfit hc =>
    intro cs h
    rw [split] at h
    simp [he, hfit, hc] at h
  | case4 s he hfit hne i rest hlt ih =>
    intro cs h c hc hsep
    rw [split] at h
    simp only [he, hfit, hne, ite_false, Bool.false_eq_true] at h
    rw [dite_eq_left (by exact hlt)] at h
    obtain ⟨tail, htail, rfl⟩ := Option.map_eq_some_iff.mp h
    cases tail with
    | nil => simp at hc
    | cons d tail =>
      rw [List.dropLast_cons_cons] at hc
      rcases List.mem_cons.mp hc with rfl | hc
      · have hmem := pyPick_picks limit s (candidates pyBreak utf8 limit s)
          (fun h0 => hne (List.isEmpty_iff.mpr h0))
        obtain ⟨_, hlen, hbr, _⟩ := mem_candidates hmem
        change i < s.length at hlen
        change pyBreak s i = true at hbr
        change (s.drop i).takeWhile pySpace = [] at hsep
        have hnext : pySpace s[i] = false := by
          rw [List.drop_eq_getElem_cons hlen, List.takeWhile_cons] at hsep
          cases hx : pySpace s[i] <;> simp [hx] at hsep ⊢
        have hspace : isBoundary pySpace s i = false := by
          unfold isBoundary
          rw [List.getElem?_eq_getElem hlen]
          split
          · rename_i b _ hb
            simp [← Option.some.inj hb, hnext]
          · rfl
        simp only [pyBreak, hspace, Bool.false_or] at hbr
        obtain ⟨m, hm⟩ := Option.isSome_iff_exists.mp hbr
        unfold cjkMark at hm
        split at hm
        · simp at hm
        split at hm
        · simp at hm
        rw [Option.filter_eq_some_iff] at hm
        obtain ⟨hhead, hmark⟩ := hm
        have hmark' : m ∈ cjkMarks := by simpa using hmark
        -- Dropping quotes as well as closers still stops at the mark.
        have key : ∀ l : List Char, (l.dropWhile closers.contains).head? = some m →
            (l.dropWhile (closers ++ quotes).contains).head? = some m := by
          have stop : ∀ x ∈ cjkMarks, (closers ++ quotes).contains x = false := by decide
          have more : ∀ x ∈ closers, (closers ++ quotes).contains x = true := by decide
          intro l
          induction l with
          | nil => simp
          | cons a l ihl =>
            intro hl
            rw [List.dropWhile_cons] at hl ⊢
            by_cases ha : closers.contains a = true
            · rw [ite_eq_left ha] at hl
              rw [ite_eq_left (more a (by simpa using ha))]
              exact ihl hl
            · rw [ite_eq_right ha, List.head?_cons] at hl
              have ham : a = m := Option.some.inj hl
              rw [ham, stop m hmark']
              simp
        change withSeparator (s.take i) ((s.drop i).takeWhile pySpace) = s.take i
        rw [hsep]
        unfold withSeparator
        rw [key _ hhead]
        simp [hmark']
      · exact ih (d :: tail) htail c hc hsep
  | case5 s he hfit hne i rest hlt =>
    intro cs h
    rw [split] at h
    simp only [he, hfit, hne, ite_false, Bool.false_eq_true] at h
    rw [dite_eq_right (by exact hlt)] at h
    exact absurd h (by simp)

theorem rejoin_id : ∀ cs, CutsAreMarked cs → rejoin id cs = joined cs
  | [], _ => rfl
  | [c], _ => by simp [rejoin, joined]
  | c :: d :: cs, h => by
    have tail : CutsAreMarked (d :: cs) := fun x hx =>
      h x (by rw [List.dropLast_cons_cons]; exact List.mem_cons_of_mem _ hx)
    have head : withSeparator c.text c.sep = c.text ++ c.sep := by
      by_cases hsep : c.sep = []
      · rw [h c (by simp) hsep, hsep, List.append_nil]
      · simp [withSeparator, hsep]
    simp [rejoin, head, rejoin_id (d :: cs) tail, joined]

/-- Rejoining untranslated chunks gives back the input: the added spacing never
changes CJK text. -/
theorem py_rejoin_id (limit : Nat) (s : List Char) (cs : List (Chunk Char))
    (h : pySplit limit s = some cs) : rejoin id cs = s := by
  rw [rejoin_id cs (split_cuts_marked limit s cs h)]
  exact split_lossless s cs h

end Sonify.Python
