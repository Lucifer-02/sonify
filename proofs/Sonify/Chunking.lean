/-!
Model of `_split_chunks` in `src/sonify/core/translator.py`.

The text is a list of arbitrary characters `α`; `sp` is `str.isspace` and `w`
is the UTF-8 length. `br s i` says that `s` may be cut before index `i`, and
`pick` is any function choosing one of those cuts (the paragraph/sentence/word
preference). The Python rules are instantiated in `Sonify/Python.lean`.
-/

namespace Sonify.Chunking

variable {α : Type}

structure Chunk (α : Type) where
  text : List α
  sep : List α

def size (w : α → Nat) : List α → Nat
  | [] => 0
  | a :: s => w a + size w s

/-- Index `i` ends a word: `s[i-1]` is not a space and `s[i]` is one. -/
def isBoundary (sp : α → Bool) (s : List α) (i : Nat) : Bool :=
  match s[i - 1]?, s[i]? with
  | some a, some b => decide (0 < i) && !sp a && sp b
  | _, _ => false

def candidates (br : List α → Nat → Bool) (w : α → Nat) (limit : Nat)
    (s : List α) : List Nat :=
  (List.range s.length).filter fun i =>
    decide (0 < i) && br s i && decide (size w (s.take i) ≤ limit)

/-- `none` is the "word too long" error. `s` is the not yet consumed suffix. -/
def split (sp : α → Bool) (br : List α → Nat → Bool) (w : α → Nat) (limit : Nat)
    (pick : List α → List Nat → Nat) (s : List α) : Option (List (Chunk α)) :=
  if s.isEmpty then some []
  else if size w s ≤ limit then some [⟨s, []⟩]
  else if (candidates br w limit s).isEmpty then none
  else
    let i := pick s (candidates br w limit s)
    let rest := s.drop i
    if _h : (rest.dropWhile sp).length < s.length then
      (split sp br w limit pick (rest.dropWhile sp)).map
        (⟨s.take i, rest.takeWhile sp⟩ :: ·)
    else none
termination_by s.length

def joined (cs : List (Chunk α)) : List α :=
  cs.flatMap fun c => c.text ++ c.sep

variable {sp : α → Bool} {br : List α → Nat → Bool} {w : α → Nat} {limit : Nat} {pick : List α → List Nat → Nat}

/-- The only requirement on the heuristics. -/
def Picks (pick : List α → List Nat → Nat) : Prop :=
  ∀ s l, l ≠ [] → pick s l ∈ l

theorem mem_candidates {s : List α} {i : Nat} (h : i ∈ candidates br w limit s) :
    0 < i ∧ i < s.length ∧ br s i = true ∧ size w (s.take i) ≤ limit := by
  simp only [candidates, List.mem_filter, List.mem_range, Bool.and_eq_true,
    decide_eq_true_eq] at h
  exact ⟨h.2.1.1, h.1, h.2.1.2, h.2.2⟩

theorem candidates_intro {s : List α} {i : Nat} (h0 : 0 < i) (hlt : i < s.length)
    (hb : br s i = true) (hs : size w (s.take i) ≤ limit) :
    i ∈ candidates br w limit s := by
  simp [candidates, h0, hlt, hb, hs]

/-- No character is lost, duplicated or reordered. -/
theorem split_lossless (s : List α) :
    ∀ cs, split sp br w limit pick s = some cs → joined cs = s := by
  induction s using split.induct sp br w limit pick with
  | case1 s he =>
    intro cs h
    rw [split] at h
    simp [he] at h
    subst h
    simp [joined, List.isEmpty_iff.mp he]
  | case2 s he hfit =>
    intro cs h
    rw [split] at h
    simp [he, hfit] at h
    subst h
    simp [joined]
  | case3 s he hfit hc =>
    intro cs h
    rw [split] at h
    simp [he, hfit, hc] at h
  | case4 s he hfit hc i rest hlt ih =>
    intro cs h
    rw [split] at h
    simp only [he, hfit, hc, ite_false, Bool.false_eq_true] at h
    rw [dite_eq_left (by exact hlt)] at h
    obtain ⟨tail, htail, rfl⟩ := Option.map_eq_some_iff.mp h
    have := ih tail htail
    simp only [joined, List.flatMap_cons] at this ⊢
    rw [this, List.append_assoc, List.takeWhile_append_dropWhile, List.take_append_drop]
  | case5 s he hfit hc i rest hlt =>
    intro cs h
    rw [split] at h
    simp only [he, hfit, hc, ite_false, Bool.false_eq_true] at h
    rw [dite_eq_right (by exact hlt)] at h
    exact absurd h (by simp)

/-- Every request fits the provider's byte budget. -/
theorem split_fits (hp : Picks pick) (s : List α) :
    ∀ cs, split sp br w limit pick s = some cs → ∀ c ∈ cs, size w c.text ≤ limit := by
  induction s using split.induct sp br w limit pick with
  | case1 s he =>
    intro cs h
    rw [split] at h
    simp [he] at h
    subst h
    simp
  | case2 s he hfit =>
    intro cs h c hc
    rw [split] at h
    simp [he, hfit] at h
    subst h
    simp at hc
    subst hc
    exact hfit
  | case3 s he hfit hc =>
    intro cs h
    rw [split] at h
    simp [he, hfit, hc] at h
  | case4 s he hfit hne i rest hlt ih =>
    intro cs h c hc
    rw [split] at h
    simp only [he, hfit, hne, ite_false, Bool.false_eq_true] at h
    rw [dite_eq_left (by exact hlt)] at h
    obtain ⟨tail, htail, rfl⟩ := Option.map_eq_some_iff.mp h
    rcases List.mem_cons.mp hc with rfl | hmem
    · have hmem := hp s (candidates br w limit s)
        (fun h0 => hne (List.isEmpty_iff.mpr h0))
      exact (mem_candidates hmem).2.2.2
    · exact ih tail htail c hmem
  | case5 s he hfit hne i rest hlt =>
    intro cs h
    rw [split] at h
    simp only [he, hfit, hne, ite_false, Bool.false_eq_true] at h
    rw [dite_eq_right (by exact hlt)] at h
    exact absurd h (by simp)

/-- Splitting succeeds on every text satisfying an invariant `P` that always
offers a cut when the text is too long, and survives that cut. -/
theorem split_succeeds_of (hp : Picks pick) (P : List α → Prop)
    (hcut : ∀ s, P s → size w s ≤ limit ∨ ∃ i, i ∈ candidates br w limit s)
    (hnext : ∀ s i, P s → i ∈ candidates br w limit s → P ((s.drop i).dropWhile sp))
    (s : List α) : P s → (split sp br w limit pick s).isSome = true := by
  induction s using split.induct sp br w limit pick with
  | case1 s he => intro _; rw [split]; simp [he]
  | case2 s he hfit => intro _; rw [split]; simp [he, hfit]
  | case3 s he hfit hc =>
    intro hP
    rcases hcut s hP with h | ⟨i, hi⟩
    · exact absurd h hfit
    · rw [List.isEmpty_iff.mp hc] at hi
      simp at hi
  | case4 s he hfit hne i rest hlt ih =>
    intro hP
    rw [split]
    simp only [he, hfit, hne, ite_false, Bool.false_eq_true]
    rw [dite_eq_left (by exact hlt), Option.isSome_map]
    exact ih (hnext s i hP
      (hp s (candidates br w limit s) (fun h0 => hne (List.isEmpty_iff.mpr h0))))
  | case5 s he hfit hne i rest hlt =>
    intro _
    exfalso
    apply hlt
    have hmem := hp s (candidates br w limit s) (fun h0 => hne (List.isEmpty_iff.mpr h0))
    have hi := mem_candidates hmem
    have h1 : (rest.dropWhile sp).length ≤ rest.length :=
      (List.dropWhile_sublist sp).length_le
    have h2 : rest.length = s.length - i := List.length_drop
    have h3 : 0 < i := hi.1
    have h4 : i < s.length := hi.2.1
    omega

/-- A text that does not start with a space and has no over-long word. -/
def ShortWords (sp : α → Bool) (w : α → Nat) (limit : Nat) (s : List α) : Prop :=
  (∀ a ∈ s.head?, sp a = false) ∧
  ∀ u t v, s = u ++ t ++ v → (∀ a ∈ t, sp a = false) → size w t ≤ limit

/-- As long as spaces are cut points, short words are enough to succeed. -/
theorem split_succeeds (hp : Picks pick)
    (hbr : ∀ s i, isBoundary sp s i = true → br s i = true)
    (s : List α) (h : ShortWords sp w limit s) :
    (split sp br w limit pick s).isSome = true := by
  refine split_succeeds_of hp (ShortWords sp w limit) ?_ ?_ s h
  · intro s ⟨hhead, hshort⟩
    by_cases hfit : size w s ≤ limit
    · exact .inl hfit
    right
    have hsplit : s.takeWhile (fun a => !sp a) ++ s.dropWhile (fun a => !sp a) = s :=
      List.takeWhile_append_dropWhile
    have ht : ∀ a ∈ s.takeWhile (fun a => !sp a), sp a = false := by
      intro a ha
      simpa using List.all_eq_true.mp List.all_takeWhile a ha
    have hsize := hshort [] _ (s.dropWhile fun a => !sp a) (by simp) ht
    cases hd : s.dropWhile (fun a => !sp a) with
    | nil =>
      rw [hd, List.append_nil] at hsplit
      rw [hsplit] at hsize
      exact absurd hsize hfit
    | cons b v =>
      have hb : sp b = true := by
        have := List.head?_dropWhile_not (fun a => !sp a) s
        rw [hd] at this
        simpa using this
      rw [hd] at hsplit
      generalize htk : s.takeWhile (fun a => !sp a) = t at hsplit ht hsize
      have htne : t ≠ [] := by
        intro h0
        subst h0
        simp at hsplit
        subst hsplit
        have := hhead b (by simp)
        simp [hb] at this
      have hpos : 0 < t.length := List.length_pos_iff.mpr htne
      have h1 : s[t.length]? = some b := by
        rw [← hsplit]; simp
      have h2 : s[t.length - 1]? = some (t.getLast htne) := by
        rw [← hsplit, List.getElem?_append_left (by omega),
          ← List.getLast?_eq_getElem?, List.getLast?_eq_some_getLast htne]
      have h3 : s.take t.length = t := by
        rw [← hsplit]; simp
      have hlt : t.length < s.length := by
        rw [← hsplit]; simp
      have h4 : sp (t.getLast htne) = false := ht _ (List.getLast_mem htne)
      refine ⟨t.length, candidates_intro hpos hlt (hbr _ _ ?_) (by rw [h3]; exact hsize)⟩
      unfold isBoundary
      rw [h1, h2]
      simp [hpos, h4, hb]
  · intro s i ⟨_, hshort⟩ _
    refine ⟨?_, ?_⟩
    · intro a ha
      have := List.head?_dropWhile_not sp (s.drop i)
      rw [Option.mem_def.mp ha] at this
      simpa using this
    · intro u t v huv ht
      refine hshort (s.take i ++ (s.drop i).takeWhile sp ++ u) t v ?_ ht
      have : s = s.take i ++ ((s.drop i).takeWhile sp ++ (s.drop i).dropWhile sp) := by
        rw [List.takeWhile_append_dropWhile, List.take_append_drop]
      rw [huv] at this
      simpa [List.append_assoc] using this

/-- A text with no cut point that exceeds the budget is rejected. -/
theorem split_rejects_uncuttable (s : List α) (hs : ∀ i, br s i = false)
    (hbig : limit < size w s) : split sp br w limit pick s = none := by
  have hne : s.isEmpty = false := by
    cases s with
    | nil => simp [size] at hbig
    | cons => rfl
  have hc : candidates br w limit s = [] := by
    unfold candidates
    rw [List.filter_eq_nil_iff]
    intro i _
    simp [hs i]
  rw [split]
  simp [hne, Nat.not_le.mpr hbig, hc]

end Sonify.Chunking
