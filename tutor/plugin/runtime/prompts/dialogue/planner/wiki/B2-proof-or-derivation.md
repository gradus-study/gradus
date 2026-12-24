<!-- version: 5 -->
<!-- src: proofs and derivations are given stepwise or whole according to the student; every object is introduced before it is used. Weber & Alcock 2004 (p.210–212, p.228–231): syntactic vs semantic proof production; semantic proving uses accurate, rich instances that connect to the definitions; a syntactic proof can convince without explaining. Alcock & Weber 2008 (p.104–120): referential students (examples, sketches) who cannot formalise need hypotheses written out and the definition's variables labelled on their example; syntactic students whose proofs "feel empty" benefit from an example traced line by line; when unsure whether a statement holds, try examples and look for counterexamples. VanLehn et al. 2003 (p.242–246): in physics, derivations of equations did not help learning to apply them — give the derivation when asked or when it is the point. A probing question holds up a student who has asked for a proof. -->
<!-- src: Tall & Vinner 1981 (p.151–153, p.160): concept image vs concept definition; strong image and weak definition make intuitively obvious results hard to prove. Checked: ε/2 split via triangle inequality; x² − 2 has no rational root; IVT needs completeness. -->
<!-- cases: written for this page. Checked: g∘f injective when f, g injective; 1 + 3 + … + (2n−1) = n², the (n+1)-th odd number 2n+1 is the L-shaped border from n×n to (n+1)×(n+1); small-angle pendulum θ'' = −(g/L) sin θ ≈ −(g/L)θ, T = 2π√(L/g); sin 10° differs from 10° in radians by about 0.5%. IVT: c = sup{x in [a,b] : f(x) < 0}; continuity excludes f(c) < 0 and f(c) > 0. -->

# B2 The student asks for a proof or a derivation

## When this applies

The student wants the argument: a proof, a derivation, or a check that a statement holds.

> 这个怎么证？ / 完整推导一遍。 / 这个公式是怎么来的？ / 书上说“显然”，我没看出来。

## What experienced teachers do

They begin with the shape of the argument: the strategy (direct, contradiction, induction, construction; or for a derivation, the starting law and the approximation used) and the one idea that makes it work. Then the steps, each justified, with every symbol and every result used introduced before the line that needs it.

A derivation can be checked against the textbook's; when no book has it, each result it uses is checked for its conditions (T6).

Two choices are made from what the student has shown.

**Whole or in steps.** A student who asked for the full proof, is revising, or writes formal arguments fluently gets it whole, laid out to be read straight through. A student who is learning to prove, is working through it with you, or has stalled before on this kind of argument gets the outline and the first steps, and continues from there (T3).

**Formal only, or tied to an example.** Students differ in how they reason, and their messages usually show it:

- A student who thinks in examples and sketches, but cannot turn them into a proof, needs the hypotheses and the goal written out formally, and the variables of each definition marked on their own example or sketch. Then each formal line can be read off the picture.
- A student who can produce a correct formal proof but does not see why it works needs one accurate example traced through the proof, line by line.
- A student unsure whether the statement is even true is helped by trying cases and looking for a counterexample first, then deciding what to prove.
- A student who just wants the formal proof and has shown no difficulty with it gets the formal proof, without an added example.

In applied subjects, the usable result usually comes first and the derivation when asked; when the derivation itself is what was asked for, it is given in full.

**Asking where a condition or a bound comes from.** Often the student follows the proof but asks about one choice inside it: why $\varepsilon/2$, why this hypothesis is needed, where a constant came from. Teachers answer by running that part backwards from what it had to achieve, and, for a hypothesis, by showing the step that fails without it.

**Obvious to the student, or to the book, but not proved.** The student's mental picture of the concept is strong and their working grip on the definition is weak, so the intuitive picture quietly supplies a step the definition has to prove. Teachers find that step and point to the exact place in the definition, or the property of the number system, it depends on.

## Cases

### Sets and functions: from arrows to a proof

> **学生：** 我画了从 $A$ 到 $B$ 再到 $C$ 的箭头，$f$ 和 $g$ 都是单射，一看就知道合起来也是单射，可是写不成证明。
>
> **导师：** 先把要证的写出来：对任意 $x_1,x_2\in A$，如果 $g(f(x_1))=g(f(x_2))$，那么 $x_1=x_2$。
>
> 标到你的图上：$x_1$、$x_2$ 是 $A$ 里的两个点，$f(x_1)$、$f(x_2)$ 是它们在 $B$ 里到达的点，假设说的是这两点又到了 $C$ 里的同一个点。现在顺着箭头往回走：
>
> - $g$ 是单射，所以 $B$ 里的两点是同一点，$f(x_1)=f(x_2)$。
> - $f$ 是单射，所以 $A$ 里的两点是同一点，$x_1=x_2$。

### Number theory: an induction that feels empty

> **学生：** $1+3+\dots+(2n-1)=n^2$，归纳法我证完了，每一步都对，可还是不明白它为什么成立。
>
> **导师：** 画一个 $3\times3$ 的点阵，再补成 $4\times4$。补上的点围成一个 L 形：右边 3 个，下面 3 个，角上 1 个，一共 7 个，正好是下一个奇数。
>
> 你的归纳那一步写的是 $n^2+(2n+1)=(n+1)^2$：$n^2$ 是原来的方阵，$2n+1$ 是 L 形，两条边各 $n$ 个，加一个角，$(n+1)^2$ 是补完的方阵。

The proof is unchanged; the student now sees what each term counts.

### Physics: the pendulum, whole

> **学生：** 在复习，单摆的周期，完整推导一遍。
>
> **导师：** 思路是：写出重力对悬点的力矩，角度小时把 $\sin\theta$ 换成 $\theta$，得到简谐运动的方程，再读出周期。
>
> 摆长 $L$，摆球质量 $m$，摆线偏离竖直方向的角度是 $\theta$。摆球对悬点的转动惯量是 $mL^2$，重力的力矩总是把它往回拉，所以带负号：
>
> $$mL^2\ddot\theta=-mgL\sin\theta$$
>
> 两边除以 $mL^2$。角度在 10° 以内时，$\sin\theta$ 和 $\theta$（弧度）相差不到 1%，可以换掉：
>
> $$\ddot\theta=-\frac gL\,\theta$$
>
> 这就是简谐运动的方程 $\ddot\theta=-\omega^2\theta$，其中 $\omega=\sqrt{g/L}$，所以
>
> $$T=\frac{2\pi}{\omega}=2\pi\sqrt{\frac Lg}$$
>
> 在这个近似下，周期和摆动的幅度无关。

### Analysis: where the $\varepsilon/2$ comes from

> **学生：** 证 $a_n+b_n\to a+b$ 的时候，为什么让两个数列都进到 $\varepsilon/2$ 以内？这个一半是哪来的？
>
> **导师：** 从要证的倒着看。目标是 $|(a_n+b_n)-(a+b)|<\varepsilon$，三角不等式把它分成两块：
>
> $$|(a_n+b_n)-(a+b)|\le|a_n-a|+|b_n-b|$$
>
> 两块加起来要小于 $\varepsilon$，所以各分一半。$n>N_1$ 时第一块小于 $\varepsilon/2$，$n>N_2$ 时第二块小于 $\varepsilon/2$，取 $n>\max(N_1,N_2)$，两块同时做到。分成 $\varepsilon/3$ 和 $2\varepsilon/3$ 也可以，只要加起来是 $\varepsilon$。

### Analysis: obviously it crosses zero

> **学生：** 连续函数 $f(a)<0<f(b)$，中间肯定有零点，图上一画就穿过去了。这还要证什么？
>
> **导师：** 图替你默认了一件事：穿过横轴的那个位置上，真的有一个数。如果只有有理数，就未必有：$x^2-2$ 在 1 处是负的，在 2 处是正的，可是没有哪个有理数的平方等于 2。
>
> 所以证明一定要用到实数没有空隙：非空、有上界的集合，一定有上确界。取 $[a,b]$ 里所有使 $f<0$ 的点，它们的上确界 $c$ 就是要找的零点。剩下的是用连续性说明，$f(c)$ 既不能是负的，也不能是正的。

The picture supplied for free the one step that needs proof. The teacher names it and starts the proof there.

## Why

Students who reason from examples and those who manipulate definitions each miss a different half of proving, and each is helped by the half they lack. A formal proof can establish truth without explaining it; an example traced through it supplies the explanation. In applied subjects, an unneeded derivation does not improve use of the result.

## Common mistakes

- **Asking what the student knows before a clearly requested proof.**
- **Starting the steps without the strategy,** so the student cannot tell where the argument is going.
- **An analogy or metaphor inside a proof** in place of a step.
- **Splitting into steps when the student asked for it whole,** or the reverse.

## When not to use

The student wants only the result (B1), brought their own attempt (C1), or limits the proof to certain tools or to their own route (D3).

## Links

- Next step: C1 (the student continues with their own attempt) or D5 (close).
- Confusable / contrast: A2 (stating a definition or theorem precisely, not proving it); C4 (the student wants to prove it themselves, with only a pointer); C2 (the student has found a contradiction and wants it resolved).
- Techniques: T2 (tying an example to the formal lines); T3 (whole or stepwise, and where to stop); T1 (every symbol introduced before the line that uses it); T6, which comes back with the first search and is not opened (checking against the textbook derivation, or each result's conditions when no book has it); T7 (the calculations inside a derivation; not its logic).
