/-!
Model of `Orchestrator` in `src/sonify/core/orchestration.py`.

One event is one `with self.lock:` block, assumed atomic. Events may arrive in
any order, which covers every thread interleaving. A step returning `none` is
the `RuntimeError("Invalid transition")` raised by `_transition`.

`self.cancelling` is represented by the workers whose `cancelled` flag is set:
Python adds a job on cancel and removes it in the same block as its thread.
-/

namespace Sonify.Orchestration

inductive St where
  | idle | extracting | translating | synthesizing | playing | cancelling
  deriving DecidableEq, Repr

/-- The `NEXT` table. -/
def allowed : St → St → Bool
  | .idle, .extracting => true
  | .extracting, .translating | .extracting, .idle | .extracting, .cancelling => true
  | .translating, .synthesizing | .translating, .idle | .translating, .cancelling => true
  | .synthesizing, .playing | .synthesizing, .idle | .synthesizing, .cancelling => true
  | .playing, .idle | .playing, .cancelling => true
  | .cancelling, .idle | .cancelling, .extracting => true
  | _, _ => false

inductive Phase where
  | extract | translate | synth | play
  deriving DecidableEq, Repr

def Phase.st : Phase → St
  | .extract => .extracting
  | .translate => .translating
  | .synth => .synthesizing
  | .play => .playing

def Phase.next : Phase → Option Phase
  | .extract => some .translate
  | .translate => some .synth
  | .synth => some .play
  | .play => none

structure Worker where
  id : Nat
  phase : Phase
  cancelled : Bool

structure Sys where
  st : St := .idle
  cur : Option Nat := none
  workers : List Worker := []
  next : Nat := 0
  closed : Bool := false

def maxWorkers : Nat := 4

inductive Event where
  | toggle
  | toggleStartFails
  | stop
  | shutdown
  | advance (job : Nat)
  /-- The worker's `finally` block: success, error or cancellation. -/
  | finish (job : Nat)

def trans (s : Sys) (t : St) : Option Sys :=
  if allowed s.st t then some { s with st := t } else none

def anyCancelled (ws : List Worker) : Bool := ws.any (·.cancelled)

def mark (j : Nat) (w : Worker) : Worker :=
  if w.id = j then { w with cancelled := true } else w

def setPhase (j : Nat) (p : Phase) (w : Worker) : Worker :=
  if w.id = j then { w with phase := p } else w

def cancel (s : Sys) : Option Sys :=
  match s.cur with
  | none => some s
  | some j => trans { s with cur := none, workers := s.workers.map (mark j) } .cancelling

def spawn (s : Sys) : Option Sys :=
  trans { s with cur := some s.next
                 workers := ⟨s.next, .extract, false⟩ :: s.workers
                 next := s.next + 1 } .extracting

def toggle (s : Sys) : Option Sys :=
  if s.closed then some s
  else if s.cur.isSome then cancel s
  else if maxWorkers ≤ s.workers.length then some s
  else spawn s

/-- `toggle` while `Thread.start` raises: it still cancels a running job. -/
def toggleStartFails (s : Sys) : Option Sys :=
  if s.closed then some s
  else if s.cur.isSome then cancel s
  else if maxWorkers ≤ s.workers.length then some s
  else (trans s .extracting).bind fun s1 =>
    trans s1 (if anyCancelled s.workers then .cancelling else .idle)

def advance (s : Sys) (j : Nat) : Option Sys :=
  if s.cur = some j then
    match s.workers.find? (fun w => w.id == j) with
    | none => some s
    | some w =>
      if w.cancelled then some s
      else match w.phase.next with
        | none => some s
        | some p => trans { s with workers := s.workers.map (setPhase j p) } p.st
  else some s

def retire (rest : List Worker) (s : Sys) : Option Sys :=
  if s.cur.isNone && s.st == .cancelling && !anyCancelled rest then
    trans { s with workers := rest } .idle
  else some { s with workers := rest }

def finish (s : Sys) (j : Nat) : Option Sys :=
  if s.workers.any (fun w => w.id == j) then
    let rest := s.workers.filter (fun w => w.id != j)
    if s.cur = some j then
      (trans { s with cur := none }
        (if anyCancelled rest then .cancelling else .idle)).bind (retire rest)
    else retire rest s
  else some s

def step (s : Sys) : Event → Option Sys
  | .toggle => toggle s
  | .toggleStartFails => toggleStartFails s
  | .stop => cancel s
  | .shutdown => cancel { s with closed := true }
  | .advance j => advance s j
  | .finish j => finish s j

def run (s : Sys) : List Event → Option Sys
  | [] => some s
  | e :: es => (step s e).bind fun s' => run s' es

structure Inv (s : Sys) : Prop where
  bound : s.workers.length ≤ maxWorkers
  fresh : ∀ w ∈ s.workers, w.id < s.next
  uniq : (s.workers.map (·.id)).Nodup
  /-- The current job has a live worker and the state shows its phase. -/
  active : ∀ j, s.cur = some j →
    ∃ w ∈ s.workers, w.id = j ∧ w.cancelled = false ∧ s.st = w.phase.st
  /-- Only the current job may be uncancelled. -/
  others : ∀ w ∈ s.workers, w.cancelled = false → s.cur = some w.id
  quiet : s.cur = none →
    s.st = if anyCancelled s.workers then .cancelling else .idle

theorem inv_init : Inv {} := by
  constructor <;> simp [anyCancelled, maxWorkers]

theorem trans_ok {s : Sys} {t : St} (h : allowed s.st t = true) :
    trans s t = some { s with st := t } := by
  simp [trans, h]

theorem same_id {ws : List Worker} (hu : (ws.map (·.id)).Nodup) :
    ∀ a ∈ ws, ∀ b ∈ ws, a.id = b.id → a = b := by
  induction ws with
  | nil => simp
  | cons x xs ih =>
    rw [List.map_cons, List.nodup_cons] at hu
    obtain ⟨hx, hxs⟩ := hu
    intro a ha b hb hab
    rcases List.mem_cons.mp ha with ha' | ha' <;>
      rcases List.mem_cons.mp hb with hb' | hb'
    · rw [ha', hb']
    · exact absurd (List.mem_map.mpr ⟨b, hb', by rw [← hab, ha']⟩) hx
    · exact absurd (List.mem_map.mpr ⟨a, ha', by rw [hab, hb']⟩) hx
    · exact ih hxs a ha' b hb' hab

theorem mark_id (j : Nat) (w : Worker) : (mark j w).id = w.id := by
  unfold mark; split <;> rfl

theorem setPhase_id (j : Nat) (p : Phase) (w : Worker) : (setPhase j p w).id = w.id := by
  unfold setPhase; split <;> rfl

theorem setPhase_cancelled (j : Nat) (p : Phase) (w : Worker) :
    (setPhase j p w).cancelled = w.cancelled := by
  unfold setPhase; split <;> rfl

theorem ids_map (ws : List Worker) (f : Worker → Worker) (hf : ∀ w, (f w).id = w.id) :
    (ws.map f).map (·.id) = ws.map (·.id) := by
  rw [List.map_map]
  exact List.map_congr_left fun w _ => hf w

theorem cancel_ok {s : Sys} (h : Inv s) : ∃ s', cancel s = some s' ∧ Inv s' := by
  unfold cancel
  split
  · exact ⟨s, rfl, h⟩
  · rename_i j hj
    obtain ⟨w, hw, hid, _, hst⟩ := h.active j hj
    have ha : allowed s.st .cancelling = true := by
      rw [hst]; cases w.phase <;> rfl
    refine ⟨_, trans_ok ha, ?_⟩
    constructor
    · simpa using h.bound
    · intro x hx
      obtain ⟨y, hy, rfl⟩ := List.mem_map.mp hx
      simpa [mark_id] using h.fresh y hy
    · simpa [ids_map _ _ (mark_id j)] using h.uniq
    · intro k hk; simp at hk
    · intro x hx hc
      obtain ⟨y, hy, rfl⟩ := List.mem_map.mp hx
      by_cases hyj : y.id = j
      · simp [mark, hyj] at hc
      · simp [mark, hyj] at hc
        have := h.others y hy hc
        rw [hj] at this
        exact absurd (Option.some.inj this).symm hyj
    · intro _
      have : anyCancelled (s.workers.map (mark j)) = true := by
        unfold anyCancelled
        rw [List.any_eq_true]
        exact ⟨mark j w, List.mem_map.mpr ⟨w, hw, rfl⟩, by simp [mark, hid]⟩
      simp [this]

theorem allowed_extract {s : Sys} (h : Inv s) (hc : s.cur = none) :
    allowed s.st .extracting = true := by
  rw [h.quiet hc]; split <;> rfl

theorem spawn_ok {s : Sys} (h : Inv s) (hc : s.cur = none)
    (hroom : s.workers.length < maxWorkers) : ∃ s', spawn s = some s' ∧ Inv s' := by
  have ha : allowed s.st .extracting = true := allowed_extract h hc
  refine ⟨_, trans_ok ha, ?_⟩
  constructor
  · exact hroom
  · intro x hx
    rcases List.mem_cons.mp hx with rfl | hx
    · exact Nat.lt_succ_self _
    · exact Nat.lt_succ_of_lt (h.fresh x hx)
  · show (s.next :: s.workers.map (·.id)).Nodup
    refine List.nodup_cons.mpr ⟨?_, h.uniq⟩
    intro hm
    obtain ⟨y, hy, hid⟩ := List.mem_map.mp hm
    have := h.fresh y hy
    omega
  · intro j hj
    exact ⟨_, List.mem_cons_self, Option.some.inj hj, rfl, rfl⟩
  · intro x hx hxc
    rcases List.mem_cons.mp hx with rfl | hx
    · rfl
    · have := h.others x hx hxc
      rw [hc] at this
      simp at this
  · intro hn; simp at hn

theorem toggle_ok {s : Sys} (h : Inv s) : ∃ s', toggle s = some s' ∧ Inv s' := by
  unfold toggle
  split
  · exact ⟨s, rfl, h⟩
  split
  · exact cancel_ok h
  split
  · exact ⟨s, rfl, h⟩
  rename_i hsome hfull
  exact spawn_ok h (by simpa using hsome) (Nat.lt_of_not_le hfull)

theorem toggleStartFails_ok {s : Sys} (h : Inv s) :
    ∃ s', toggleStartFails s = some s' ∧ Inv s' := by
  unfold toggleStartFails
  split
  · exact ⟨s, rfl, h⟩
  split
  · exact cancel_ok h
  split
  · exact ⟨s, rfl, h⟩
  rename_i hsome _
  have hc : s.cur = none := by simpa using hsome
  have back : allowed .extracting
      (if anyCancelled s.workers then .cancelling else .idle) = true := by
    split <;> rfl
  refine ⟨s, ?_, h⟩
  rw [trans_ok (allowed_extract h hc)]
  simp only [Option.bind_some]
  rw [trans_ok back, ← h.quiet hc]

theorem advance_ok {s : Sys} (h : Inv s) (j : Nat) :
    ∃ s', advance s j = some s' ∧ Inv s' := by
  unfold advance
  split
  case isFalse => exact ⟨s, rfl, h⟩
  rename_i hj
  split
  · exact ⟨s, rfl, h⟩
  rename_i w hfind
  split
  · exact ⟨s, rfl, h⟩
  split
  · exact ⟨s, rfl, h⟩
  rename_i p hp
  have hw : w ∈ s.workers := List.mem_of_find?_eq_some hfind
  have hid : w.id = j := by simpa using List.find?_some hfind
  obtain ⟨v, hv, hvid, hvc, hst⟩ := h.active j hj
  have hvw : v = w := same_id h.uniq v hv w hw (hvid.trans hid.symm)
  subst hvw
  have ha : allowed s.st p.st = true := by
    rw [hst]
    revert hp
    cases v.phase <;> intro hp <;> simp [Phase.next] at hp <;> subst hp <;> rfl
  refine ⟨_, trans_ok ha, ?_⟩
  constructor
  · simpa using h.bound
  · intro x hx
    obtain ⟨y, hy, rfl⟩ := List.mem_map.mp hx
    simpa [setPhase_id] using h.fresh y hy
  · simpa [ids_map _ _ (setPhase_id j p)] using h.uniq
  · intro k hk
    have hkj : k = j := Option.some.inj (hk.symm.trans hj)
    refine ⟨setPhase j p v, List.mem_map.mpr ⟨v, hv, rfl⟩, ?_, ?_, ?_⟩
    · rw [setPhase_id, hvid, hkj]
    · rw [setPhase_cancelled, hvc]
    · simp [setPhase, hvid]
  · intro x hx hxc
    obtain ⟨y, hy, rfl⟩ := List.mem_map.mp hx
    rw [setPhase_cancelled] at hxc
    rw [setPhase_id]
    exact h.others y hy hxc
  · intro hn
    exact absurd (hj.symm.trans hn) (by simp)

theorem finish_ok {s : Sys} (h : Inv s) (j : Nat) :
    ∃ s', finish s j = some s' ∧ Inv s' := by
  unfold finish
  split
  case isFalse => exact ⟨s, rfl, h⟩
  have mem : ∀ x, x ∈ s.workers.filter (fun w => w.id != j) ↔
      x ∈ s.workers ∧ x.id ≠ j := by
    intro x; simp [List.mem_filter]
  have hb : (s.workers.filter (fun w => w.id != j)).length ≤ maxWorkers :=
    Nat.le_trans (List.length_filter_le _ _) h.bound
  have hu : ((s.workers.filter (fun w => w.id != j)).map (·.id)).Nodup :=
    List.Nodup.sublist (List.filter_sublist.map _) h.uniq
  have hf : ∀ x ∈ s.workers.filter (fun w => w.id != j), x.id < s.next :=
    fun x hx => h.fresh x ((mem x).mp hx).1
  dsimp only
  generalize hrest : s.workers.filter (fun w => w.id != j) = rest at *
  split
  · rename_i hj
    obtain ⟨w, _, _, _, hst⟩ := h.active j hj
    have ha : allowed s.st (if anyCancelled rest then .cancelling else .idle) = true := by
      rw [hst]; cases w.phase <;> split <;> rfl
    rw [trans_ok (s := { s with cur := none }) ha]
    simp only [Option.bind_some]
    have keep : retire rest
        { s with cur := none, st := if anyCancelled rest then .cancelling else .idle } =
        some { s with cur := none, workers := rest
                      st := if anyCancelled rest then .cancelling else .idle } := by
      unfold retire
      cases hc : anyCancelled rest <;> simp
    refine ⟨_, keep, ?_⟩
    refine ⟨hb, hf, hu, ?_, ?_, fun _ => rfl⟩
    · intro k hk; simp at hk
    · intro x hx hxc
      obtain ⟨hxs, hne⟩ := (mem x).mp hx
      have := h.others x hxs hxc
      rw [hj] at this
      exact absurd (Option.some.inj this).symm hne
  · rename_i hj
    unfold retire
    cases hcur : s.cur with
    | some k =>
      simp only [Option.isNone_some, Bool.false_and, Bool.false_eq_true, ite_false]
      refine ⟨_, rfl, ?_⟩
      refine ⟨hb, hf, hu, ?_, ?_, ?_⟩
      · intro i hi
        have hik : i = k := (Option.some.inj hi).symm
        obtain ⟨w, hw, hid, hwc, hst⟩ := h.active k hcur
        refine ⟨w, (mem w).mpr ⟨hw, ?_⟩, by omega, hwc, hst⟩
        intro hwj
        apply hj
        rw [hcur, ← hid, hwj]
      · intro x hx hxc
        have := h.others x ((mem x).mp hx).1 hxc
        rw [hcur] at this
        exact this
      · intro hn
        simp at hn
    | none =>
      have hq := h.quiet hcur
      have noact : ∀ x ∈ rest, x.cancelled = false → False := by
        intro x hx hxc
        have := h.others x ((mem x).mp hx).1 hxc
        rw [hcur] at this
        simp at this
      have nocur : ∀ i : Nat, (none : Option Nat) = some i → False := by
        intro i hi; simp at hi
      cases hr : anyCancelled rest with
      | true =>
        have hall : anyCancelled s.workers = true := by
          unfold anyCancelled at hr ⊢
          obtain ⟨x, hx, hxc⟩ := List.any_eq_true.mp hr
          exact List.any_eq_true.mpr ⟨x, ((mem x).mp hx).1, hxc⟩
        simp only [Bool.not_true, Bool.and_false, Bool.false_eq_true, ite_false]
        refine ⟨_, rfl, hb, hf, hu, ?_, ?_, ?_⟩
        · intro i hi; exact (nocur i hi).elim
        · intro x hx hxc; exact (noact x hx hxc).elim
        · intro _; simp [hq, hall, hr]
      | false =>
        cases hall : anyCancelled s.workers with
        | true =>
          have hs : s.st = .cancelling := by simp [hq, hall]
          have ha : allowed s.st .idle = true := by rw [hs]; rfl
          simp only [Option.isNone_none, hs, beq_self_eq_true, Bool.not_false,
            Bool.and_self, ite_true]
          refine ⟨_, trans_ok (by simp [allowed]), hb, hf, hu, ?_, ?_, ?_⟩
          · intro i hi; exact (nocur i hi).elim
          · intro x hx hxc; exact (noact x hx hxc).elim
          · intro _; simp [hr]
        | false =>
          have hs : s.st = .idle := by simp [hq, hall]
          have : (St.idle == St.cancelling) = false := rfl
          simp only [hs, this, Option.isNone_none, Bool.and_false, Bool.false_and,
            Bool.false_eq_true, ite_false]
          refine ⟨_, rfl, hb, hf, hu, ?_, ?_, ?_⟩
          · intro i hi; exact (nocur i hi).elim
          · intro x hx hxc; exact (noact x hx hxc).elim
          · intro _; simp [hr]

theorem step_ok {s : Sys} (h : Inv s) (e : Event) : ∃ s', step s e = some s' ∧ Inv s' := by
  cases e with
  | toggle => exact toggle_ok h
  | toggleStartFails => exact toggleStartFails_ok h
  | stop => exact cancel_ok h
  | shutdown =>
    exact cancel_ok ⟨h.bound, h.fresh, h.uniq, h.active, h.others, h.quiet⟩
  | advance j => exact advance_ok h j
  | finish j => exact finish_ok h j

/-- No event sequence ever raises "Invalid transition". -/
theorem run_ok {s : Sys} (h : Inv s) (es : List Event) :
    ∃ s', run s es = some s' ∧ Inv s' := by
  induction es generalizing s with
  | nil => exact ⟨s, rfl, h⟩
  | cons e es ih =>
    obtain ⟨s1, h1, i1⟩ := step_ok h e
    obtain ⟨s2, h2, i2⟩ := ih i1
    exact ⟨s2, by simp [run, h1, h2], i2⟩

/-- The same, starting from a fresh controller. -/
theorem reachable_ok (es : List Event) : ∃ s, run {} es = some s ∧ Inv s :=
  run_ok inv_init es

/-- `idle` is reported exactly when no worker thread remains. -/
theorem idle_iff_no_workers {s : Sys} (h : Inv s) : s.st = .idle ↔ s.workers = [] := by
  constructor
  · intro hidle
    cases hcur : s.cur with
    | some j =>
      obtain ⟨w, _, _, _, hst⟩ := h.active j hcur
      rw [hidle] at hst
      revert hst
      cases w.phase <;> simp [Phase.st]
    | none =>
      have hq := h.quiet hcur
      rw [hidle] at hq
      cases hw : s.workers with
      | nil => rfl
      | cons x xs =>
        have hx : x ∈ s.workers := by simp [hw]
        cases hxc : x.cancelled with
        | false =>
          have := h.others x hx hxc
          simp [hcur] at this
        | true => simp [anyCancelled, hw, hxc] at hq
  · intro hw
    cases hcur : s.cur with
    | some j =>
      obtain ⟨w, hmem, _⟩ := h.active j hcur
      simp [hw] at hmem
    | none => simpa [hw, anyCancelled] using h.quiet hcur

/-- A cancelled job can no longer change anything by advancing. -/
theorem cancelled_cannot_advance {s : Sys} (h : Inv s) {w : Worker}
    (hw : w ∈ s.workers) (hc : w.cancelled = true) : advance s w.id = some s := by
  unfold advance
  split
  case isFalse => rfl
  rename_i hj
  obtain ⟨v, hv, hid, hvc, _⟩ := h.active _ hj
  have := same_id h.uniq v hv w hw hid
  subst this
  simp [hc] at hvc

end Sonify.Orchestration
