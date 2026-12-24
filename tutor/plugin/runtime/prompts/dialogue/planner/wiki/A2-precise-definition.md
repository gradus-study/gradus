<!-- version: 5 -->
<!-- note: the true-or-false follows the requested definition; put first, it would delay what the student asked for. -->
<!-- src: Kalyuga et al. 2003: for students with prior knowledge, extra guidance is redundant and can hurt. Fyfe et al. 2014: students fluent with symbols do better going straight to the abstract. Tall & Vinner 1981 (p.151–153): concept image vs concept definition; a correctly recited definition can sit unused beside a different image — so give instances that test the image. Alcock & Weber 2008: definitions need to connect to instances. Tennyson & Park 1980: all critical attributes, near-miss non-example. VanLehn et al. 2003 (p.242–246): in applied subjects the usable general statement matters, derivations less. -->
<!-- cases: beam and |x| written for this page (checked: simply supported beam with a central load δ = FL³/(48EI), cantilever with an end load FL³/(3EI), I = bh³/12; 30 × 3 mm ruler: I = 67.5 and 6750 mm⁴, ratio 100; |x| continuous at 0 with δ = ε, not differentiable there). True/false case written for this page (checked: a limit at 0 does not require f(0) to be defined, e.g. sin x / x). Validity case: A₁…Aₙ ⊨ B iff (A₁∧…∧Aₙ)→B is a tautology. -->

# A2 Has the background, wants the precise definition or statement

## When this applies

The student has what the concept rests on and wants it stated properly.

> 给我严格的定义。 / 别打比方，直接写定义和记号。 / 这个定理完整的条件是什么？

Signs:

- The message itself uses correct notation and terms.
- Earlier in the conversation the student handled the relevant symbols fluently, or called an intuitive explanation too vague.
- The learning records cover the prerequisites; About-me shows a mathematical or similarly formal background, or a stated preference for precise statements.

## What experienced teachers do

They give the student what was asked, in the student's notation: the definition or theorem with every condition stated, each symbol introduced where it first appears (T1), and no detour through an intuitive story the student did not want.

Then, usually, one or two instances chosen to test the student's picture of the concept rather than to illustrate it: an edge case, a near miss that fails one condition, an example with a surprising property. Students can recite a correct definition while reasoning with a different mental picture; an instance at the edge brings the two together. A short true-or-false statement right after the definition does the same, bringing the student's existing picture into view.

In engineering and physics, the general statement the student can apply comes first and the derivation when asked; in mathematics the definition or theorem is the knowledge itself.

How far to go varies. A student who asked for the definition alone gets it with, at most, one line on how it is used. A student revising for a proof-based course may want the near miss as well. Students who reject everyday comparisons get none; if intuition is wanted, it is intuition inside the subject (B3).

## Cases

### Logic: a definition with its working form

> **学生：** 我们在学命题逻辑。“有效的论证”严格的定义是什么？别打比方。
>
> **导师：** 设前提是 $A_1,\dots,A_n$，结论是 $B$。一个赋值（truth assignment），就是给每个命题变元指定真或假。论证有效，是指每一个让 $A_1,\dots,A_n$ 全部为真的赋值，也让 $B$ 为真。检验时常用一个等价的说法：$(A_1\land\dots\land A_n)\to B$ 在真值表的每一行都为真。

The second sentence of the definition is there because the third uses the word; the last gives the form the student will check with.

### Structural engineering: a usable statement first

> **学生：** 直尺两头架起来，在正中压一下，平放弯得厉害，立起来几乎不弯。材料力学里一般的规律是什么？直接给能用的式子。
>
> **导师：** 两头架着、正中受力 $F$ 的梁，中点下沉
>
> $$\delta=\frac{FL^3}{48EI},\qquad I=\frac{bh^3}{12}$$
>
> $L$ 是两个支点的距离，$E$ 是材料的弹性模量。$I$ 是矩形截面的惯性矩，$h$ 是截面顺着受力方向的那条边，$b$ 是另一条边。条件是下沉量远小于 $L$，松手以后能弹回来。
>
> 如果你的尺子宽 30 mm、厚 3 mm，平放时 $h=3$，$I=67.5\ \text{mm}^4$；立起来 $h=30$，$I=6750\ \text{mm}^4$。$I$ 差 100 倍，下沉量也差 100 倍。
>
> **学生：** 下一题的梁是一头固定、另一头受力，这个式子还能用吗？
>
> **导师：** 样子不变，系数要换：受力那一头下沉 $\delta=\frac{FL^3}{3EI}$，$L$ 是梁的长度。$I$ 还是那样算。

The student asked for something to use, so the statement comes with the meaning of each letter, its conditions and the ruler they had in hand. Where 48 and 3 come from is a derivation, given if they ask (B2).

### Analysis: an instance that tests the picture

The tutor has given the $\varepsilon$–$\delta$ definition of continuity, with $x^2$ and $\sin x$ as instances.

> **学生：** 明白了，连续就是图像很光滑，没有折角。
>
> **导师：** 有折角也可以连续。看 $|x|$ 在 $0$ 处：要让 $\big||x|-|0|\big|<\varepsilon$，取 $\delta=\varepsilon$ 就够了，所以它在 $0$ 连续，而图像在那里正好有一个折角。定义只要求 $x$ 靠近 $0$ 时，函数值靠近 $f(0)$，没有提到切线。我前面举的 $x^2$ 和 $\sin x$ 都是光滑的，容易让人以为光滑也是条件。

Both earlier instances had a property the definition does not ask for, and the student took it for part of the concept. With $|x|$ beside them from the start, this turn would not have been needed.

### Calculus: a true-or-false after the definition

> **学生：** 下周考分析，把 $x\to0$ 时函数极限的定义完整写一遍。
>
> **导师：** $\lim_{x\to0}f(x)=L$ 是说：对任意 $\varepsilon>0$，存在 $\delta>0$，使得只要 $0<|x|<\delta$，就有 $|f(x)-L|<\varepsilon$。这里 $f$ 在 $0$ 附近有定义，$0$ 本身除外。
>
> 判断一句，看看定义在管什么：$f$ 在 $0$ 处有极限，那么 $f$ 在 $0$ 处有定义。
>
> **学生：** 对吧？极限不就是它在那里的值吗？
>
> **导师：** 不对。定义里写着 $0<|x|$，$0$ 这一点从来没有查过。$\frac{\sin x}x$ 在 $0$ 处没有定义，极限却是 1。

The definition came first and whole. The statement then drew out a picture of the limit that reciting the definition would have left hidden.

## Why

For students with the background, the guidance a novice needs is redundant and can get in the way; students fluent in the symbols learn faster going straight to them. A precise definition is not the end of the matter, because students often keep using an earlier picture of the concept beside it. Instances chosen at the concept's edge are what expose and correct that picture.

## Common mistakes

- **An intuitive warm-up** the student did not ask for, before the definition they did ask for.
- **Everyday metaphors** in place of the definition or its consequences.
- **The textbook's notation** replacing the student's without a word.
- **Stopping at the definition** when the student's picture is clearly different from it.
- **Conditions missing** from the definition, or paraphrased so that a non-example satisfies it.

## When not to use

The concept is new and the student lacks the prerequisites (A1); the student wants it proved (B2); the student wants a fact or a value, not a concept (B1).

## Links

- Next step: B2 (prove it), B3 (if they now want intuition inside the subject), C1 (if they offer their own reading of it).
- Confusable / contrast: A1 (first contact without the background); B1 (a fact or value rather than a concept).
- Techniques: T1 (names and notation); T2 (an instance tied to the formal statement).
