// MIT-licensed project file (not derived from DeepTutor sources).
/** Synthetic content only; this fixture never loads a student's sources. */
export const PRESENTATION_DEMO =
  String.raw`# Counting outcomes

**An outcome** is one possible result. Let *x* be a variable and use the command ` +
  '`count()`' +
  String.raw`.
For a synthetic example, $x=2$，so $x^2=4$:cite[1,2,3,4]{loc="p. 3"}.

## A short derivation

$$
\begin{aligned}
a &= b + 1 \\
c &= a + 2
\end{aligned}
\tag{1}
$$

Use:eqref[Eq. (1)]{n=1}, or:eqref[the equation above].
Chemistry uses $\ce{H2SO4}$.

$$
\ce{2H2 + O2 -> 2H2O}
$$

- First outcome
  - A nested outcome
- Second outcome

1. Count the outcomes.
2. Compare the counts.

> A synthetic quotation for checking the reading layout.

The picture below shows four synthetic outcomes.

::figure[Four outcomes with $x=2$]{n=1 label="Figure 1" src="/presentation-demo.svg" source=1 note="Source: synthetic reference [1]."}

:::table[Outcome counts]{n=1 label="Table 1" source=1 note="Source: synthetic reference [1]."}
| Event | Count | Probability |
|---|---|---|
| A | 2 | $1/2$ |
| B | 2 | $1/2$ |
:::

Try:exercise[Exercise 1]{id="synthetic-exercise"}.

:::code[Counting outcomes]{n=1 label="Code 1" source=2 note="Adapted from synthetic reference [2]."}
` +
  '```python\ncount = sum([1, 1, 1, 1])\n```\n:::\n\n```pseudocode\nFOR each outcome\n  count ← count + 1\n```\n\n```text\n4\n```\n\n' +
  String.raw`::viz[An outcome diagram is being prepared]{handle="synthetic-pending" status=pending}

::viz[An outcome diagram is ready]{handle="synthetic-ready" status=ready}

::viz[An outcome diagram could not be prepared]{handle="synthetic-failed" status=failed}

Unknown inline:future[visible label]. Unknown leaf:

::future[Visible paragraph]

:::future[Literal wrapper title]
Literal container source with $x=2$.
:::

> :::future[Title]
> Body
> :::

:::references[References]
::ref[Synthetic counting notes. p. 3.]{n=1}
::ref[Synthetic programming notes. p. 4.]{n=2}
::ref[Synthetic source three.]{n=3}
::ref[Synthetic source four.]{n=4}
::ref[Synthetic exercise bank.]{kind=exercise_bank}
:::`

export const LEGACY_PRESENTATION_DEMO = String.raw`### Legacy section

A synthetic claim [1]. A second claim [1, p.3].

![Figure 1 Four outcomes](/presentation-demo.svg)

Figure 1. Four outcomes

### 参考与引用

[1] Synthetic reference, p. 3.
`
