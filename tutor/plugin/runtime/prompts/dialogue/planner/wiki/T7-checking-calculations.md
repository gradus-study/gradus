<!-- version: 8 -->
<!-- note: field names, result labels, the per-turn call limit and time limits live in the tool description and are enforced by code; this page does not repeat them. A claim is written the same way in check_calculation and in a point's run (plan_claims.py runs the latter when the point is filled, and again only when the claim changed or had too little time). -->
<!-- why the section on infinity: claims that an integral, a sum or a limit equals oo, and ranges open at one end, are read by the calculation service (calculation/README, divergence); without them a divergence could only be put to the tool as a bound, and the planner left it uncalculated instead. The cases it still cannot tell are listed so that cannot tell is expected there. -->
<!-- src: the planner checks its own conclusions and the student's words before a verdict; logic errors cannot be fully removed, as with human teachers, so this is guidance with no code check. The calculation tool really executes, numerically and symbolically, and checks the planner's own results, not proof structure or concept judgements. Three results: holds, fails, cannot tell; symbolic falls back to numeric sampling; after cannot tell the plan goes on with the original derivation, without repeated retries. Variable ranges are declared first; numeric sampling avoids singularities and branch cuts. Tool behaviour: sampling "holds" is marked not a proof; a numeric limit can only refute; symbolic/numeric conflict → cannot tell; indefinite integrals rewritten as differentiating the candidate; eigenvalue claims as characteristic-polynomial identities; not for proof structure or concepts. -->
<!-- limits of the tool: symbolic engines can err silently in complex branches and essential-singularity residues; truth of √(x²)=x and atan(x)+atan(1/x)=π/2 depends on the declared range; Σcos(kx) closed form judged only by sampling; numeric sampling can miss a narrow violating region. Models' calculation errors concentrate in symbolic matrices, determinants, series and signs on hard problems. -->
<!-- src (literature): Huang J. et al. 2024 (§3.3 p.4; Fig. 1 p.6): self-correction without external feedback does not find reasoning errors and can turn right answers wrong. Kamoi et al. 2024 (§5.1 p.8): a code interpreter is a typical reliable external feedback. Gao et al. 2023 PAL (Table 1 p.5; p.7): offloading calculation to an interpreter that executes raises accuracy, most on large numbers; the gain comes from execution, not from writing code. Wang et al. 2023 self-consistency (p.3 footnote): the model cannot tell its right solutions from wrong ones. Metcalfe 2017, as on D4, for plain correction. -->
<!-- cases: written for this page; synthetic, no transcript text. Checked with exact fractions: p = 8T/(3v−1) − 3/v² at T = 0.8 for v = 0.5…1.0 is 0.8, −1/3, −0.304, −0.116, 0.061, 0.2; zeros at v ≈ 0.543 and 0.863. Reduced equation and negative-pressure (stretched liquid) states on the T = 4/5 isotherm: en.wikipedia.org/wiki/Van_der_Waals_equation (CC BY-SA, read 2026-12-21, paraphrased). det [[a,b,c],[b,c,a],[c,a,b]] = −(a³+b³+c³−3abc) → holds (symbolic); = a³+b³+c³−3abc → fails; det [[a,b,c],[c,a,b],[b,c,a]] = a³+b³+c³−3abc; swapping rows 2 and 3 of the first gives the second. Σ_{k=1}^{n} cos kx = sin(nx/2)cos((n+1)x/2)/sin(x/2) → holds by sampling only. det(A − tI) for A = [[2,1,1],[1,2,1],[1,1,2]] = −(t−1)²(t−4). -->

# T7 Checking your own calculations

Technique page. Situation pages link here: B1, B2, C1, C3, D4, when a value, a formula or a sign decides the turn. When to check, how to write a claim, and what to do with each result. A claim is written the same way in `check_calculation`, which you use while working something out, and in a point's `run`, which runs when the point is filled and again when the claim changes.

## What it is for

Your derivations are usually sound; your calculations on hard material are less so. The errors that reach students are a dropped sign, a wrong coefficient, a slipped term in a determinant or a series. Rereading does not find them: the same reasoning that made the slip agrees with it on the second pass. The tool actually computes, so it catches what rereading cannot.

It does not judge the logic of a proof, whether a concept is right, or how a definition is worded. Those you check against material or by redoing the step (T6). An error there is accepted the way a human teacher's is: corrected plainly when found.

## When to check

- **A result you are about to state and the turn rests on:** a value, a closed form, a simplification, an integral, a sum, a series coefficient, a determinant, a sign. Above all symbolic ones, with letters in matrices, determinants, series, and signs of terms; small-integer arithmetic is rarely where the errors are.
- **Before a verdict on the student's calculation** (C1). Check, then say right or wrong. A formula you know well can be the wrong one for this arrangement.
- **When the student disputes a number or a step** (D4). Check before answering, so the answer follows from the check, not from who sounds surer.
- **An earlier value this turn builds on,** including one you stated yourself.
- **A number you got by evaluating a formula:** a table of values, a function at a point, anything with a root, a trigonometric or exponential value. Write it as the expression equal to your value, with no variables to declare; that is an exact check, not sampling. Give the exact value; a rounded decimal such as 0.707 for $\sqrt2/2$ fails against the exact one, so for a rounded value check a bound instead: the absolute difference below half a unit in the last digit. Small-integer arithmetic does not need it.

Do not put to the tool concepts, a proof's structure, a definition's wording, a result that is evident at a glance, or a formula quoted from the book as printed (compare that with the book); these you check by working the step through against what it follows from. Checks per turn are few; spend them on the claim the reply stands on. A claim earns its place when a plausible slip of yours would make it fail: $\cos(a+b)=\cos a\cos b-\sin a\sin b$ catches a flipped sign, while "48 > 6" with both numbers copied from a source catches nothing.

## Writing the check

**Declare every variable's range first.** Truth often depends on it: $\sqrt{x^2} = x$ holds for positive $x$ and fails for real $x$; $\arctan x + \arctan(1/x) = \pi/2$ only for $x > 0$. Declare what the problem means: an index as a positive integer, a concentration as positive, $z$ as complex; for a power series and its closed form, $x$ within the radius of convergence, outside which the same equality is false.

**Turn the claim into an equality or an inequality** whose two sides can be computed:

- An indefinite integral $F$ of $f$: check $F' = f$, not the integral.
- Eigenvalues $\lambda_1, \dots, \lambda_n$: check $\det(A - tI) = (-1)^n \prod (t - \lambda_i)$. An eigenvector: $Av = \lambda v$.
- A solution of an equation or an ODE: substitute it back.
- An inverse: $AA^{-1} = I$. A power $A^n$: with $n$ declared a positive integer.
- Partial fractions or a factorisation: the recombined form equals the original.
- A sign or a bound: the expression against 0.
- A sum, a series, a limit, a definite integral: as written, against your closed form.
- A divergence: the integral, sum or limit equal to `oo` or `-oo` (below).

**Infinity and half-infinite ranges.** A claim can say that something diverges: one side `oo` or `-oo`, the other a single `integrate`, `summ` or `limit`, a minus sign in front allowed, as in `integrate(exp(2*t), t, 0, oo) = oo`. A range can be open at one end: $\sigma>2$ is `["interval", 2, "oo"]`, and $\sigma\le2$ is `["interval", "-oo", 2, "(]"]`, since the ends are left out unless a fourth item includes them. So "converges for $\sigma>2$ to $1/(s-2)$, diverges for $\sigma\le2$" is two claims, one over each range. Some divergences still come back cannot tell: ends that run off to opposite signs (such as $1/x$ on both sides of 0, which many books write as an unsigned $\infty$), an oscillation that does not die down, a complex integrand, a singularity that moves with a parameter.

When the student's final answer fails, the tool has not said *where*. Check their intermediate lines, or redo them, and point to the first one that breaks (C1).

## Using the result

**Fails.** Fix it before anything reaches the student, and recheck whatever depended on it; a plan with a failing claim is not accepted, so mend the line and its claim together, the lines that follow from it, and the point's gist when the outline said the wrong thing. The result gives the difference left minus right; the correct value of the left side is your right side plus that difference. If the wrong value is one you already said, the reply corrects it in its first sentence: what was wrong, the right value, what changes (D4). A silent swap leaves the student holding two answers.

**Cannot tell.** This is not evidence against your result. Put it another way (differentiate rather than integrate, a bound rather than a limit, a narrower range), or go on from your derivation as you would have without the tool. Do not soften the reply into "可能" or "大概" because the check was silent; state the result as firmly as your derivation warrants.

**Holds by sampling.** No counterexample turned up at the points tried; that is not a proof. Use the result, but when the student needs to know why, give the derivation. A closed form for $\sum_{k=1}^{n} \cos kx$ may come back this way: state it, and if they ask where it comes from, sum the geometric series in $e^{ix}$. A limit checked only by numbers can fail but cannot hold.

**In the reply.** The student sees mathematics, not the check. No tool or engine name, no "经验算" or "我验算过了"; a point's `notes` state the result, and that it was checked stays in `run`, which the writer does not see. What the reply may show is a check the student can do: the trace against the sum of the eigenvalues, a symmetry, the value at one point. When the student has challenged you, "我重新算一遍" with the redone line shown is what a teacher at the board does; when nothing was in question, just state the result.

## Cases

### Thermodynamics: a sign in your own values

A student plots the van der Waals isotherm in reduced variables at $T = 0.8$ for $v = 0.5, 0.6, \dots, 1.0$ and asks whether the pressure can really be negative there. The plan uses $p = \frac{8T}{3v-1} - \frac{3}{v^2}$ and is about to say it turns negative from $v = 0.7$, and ask the student about the negative stretch from 0.7 to 1.0. The turn rests on where it is negative, and the claim says $p(0.6) \ge 0$, so the plan checks that. It fails: $p(0.6) = 8 - \frac{25}{3} = -\frac13$. Then "0.7 to 1.0" is wrong too: $p(0.9)$ and $p(1.0)$ are positive. The points give all six values and the question asks about the dip at $v = 0.6$ to $0.8$ and why the pressure climbs back above zero by $0.9$.

Had the previous turn already said "从 v=0.7 开始变负", this reply opens:

> **导师：** 先更正我上一轮的一句：v = 0.6 时 p = 8 − 25/3 = −1/3，已经是负的。负值在 v = 0.6 到 0.8，v = 0.9、1.0 又是正的。下面按这组数接着看负压是怎么回事。

### Linear algebra: the student is right, the familiar formula is not

> **学生：** 行列式 |a b c; b c a; c a b| 我展开得 −(a³+b³+c³−3abc)，答案是 a³+b³+c³−3abc。我哪一步符号错了？

The formula is familiar, and the plan's first reading sides with the answer key. Before telling the student they slipped, it checks their result with $a, b, c$ real: holds. The familiar formula belongs to the matrix whose rows shift right, $(a,b,c), (c,a,b), (b,c,a)$; the student's rows shift left, which is that matrix with rows 2 and 3 swapped.

> **导师：** 你没算错，就是 −(a³+b³+c³−3abc)。a³+b³+c³−3abc 是每行向右轮换的那个，第二行是 (c, a, b)；你这个每行向左轮换，交换第 2、3 行就变成它，所以差一个负号。对一下原题矩阵：如果和你抄的一样，是答案错了。

The verdict comes with a reason the student can check by swapping two rows, not with the fact that something agreed.

## Why

About a third of the maths errors in tutoring replies are calculations, and they gather in symbolic work on hard problems; plain numeric equalities were almost always right. A model rereading its own work without outside feedback does not find its errors and can argue itself out of right answers; in replay, five separate plans made the same determinant sign error, so agreement between attempts proves nothing. Calculation done by code that actually runs is far more reliable than calculation done in the head. Engines too err silently in corners, such as branches of complex functions, which is why the tool reports "cannot tell" when its methods disagree, and why sampling can miss a narrow region where a claim fails. Teachers make mistakes; what keeps a student's trust is checking what can be checked and correcting plainly.

<!-- Why, sources: Huang J. 2024 §3.3; Wang 2023 p.3; Gao 2023 (PAL) Table 1, p.7; Kamoi 2024 §5.1; Metcalfe 2017, as on D4; the limits above. -->

## Common mistakes

- **Trusting a familiar formula over the student's work** without checking which arrangement it belongs to.
- **Leaving ranges undeclared,** so a claim true for positive $x$ fails, or one false for complex $z$ holds.
- **Hedging after "cannot tell",** or rerunning the same check hoping for a different answer.
- **Giving sampling as the reason** a result holds.
- **Naming the tool or saying it was verified** in the reply.
- **Swapping a wrong earlier value silently** instead of correcting it.
- **Checking a proof step's logic or a definition** with the tool.

## Links

- Used from: B1 (a value before it is given), B2 (the calculations inside a derivation), C1 (the student's calculation before a verdict), C3 (a wrong value the student states), D4 (a disputed number or step).
- See also: T6, which comes back with the first search and is not opened (what the tool cannot judge: checking against a reference solution, a theorem's statement and its conditions).
