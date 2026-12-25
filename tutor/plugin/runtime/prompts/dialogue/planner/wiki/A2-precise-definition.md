<!-- version: 6 -->
<!-- note: the true-or-false follows the requested definition; put first, it would delay what the student asked for. -->
<!-- src: Kalyuga et al. 2003: for students with prior knowledge, extra guidance is redundant and can hurt. Fyfe et al. 2014: students fluent with symbols do better going straight to the abstract. Tall & Vinner 1981 (p.151–153): concept image vs concept definition; a correctly recited definition can sit unused beside a different image — so give instances that test the image. Alcock & Weber 2008: definitions need to connect to instances. Tennyson & Park 1980: all critical attributes, near-miss non-example. VanLehn et al. 2003 (p.242–246): in applied subjects the usable general statement matters, derivations less. -->
<!-- cases: Quantifier case: situation from Wikipedia Reference Desk, Mathematics, 2010 February 3, "Do quantifier orders matter?", en.wikipedia.org/wiki/Wikipedia:Reference_desk/Archives/Mathematics/2010_February_3, CC BY-SA 4.0; situation only, all wording new. Taken: a student who writes quantifiers asks whether the two orders are equivalent; the first reply is an everyday reading ("x loves y") with no yes or no, later replies say no and point to "the same y", one ties it to uniform convergence. Changed: the everyday reading is the tutor's first turn and the student turns it down; the integers example and the one-way implication are new. Checked: over the integers ∀x∃y (y > x) is true; ∃y∀x (y > x) is false (x = y fails); ∃y∀x P ⊨ ∀x∃y P, not conversely. Beam case: situation from Galileo, Two New Sciences, transl. Crew and de Salvio (1914), second day, proposition 2, p.117–118, archive.org/details/dialoguesconcer01galigoog, public domain (Crew d. 1953, de Salvio d. 1938). Taken: someone sees a ruler on edge hold far more than one laid flat and asks the general rule; the answer is about breaking. Changed: Galileo's reasoning is not used; the tutor first answers about bending and the student says they meant breaking, the quantity Galileo's question is about; statements are current beam theory. Checked: elastic beam, bending stress σ = M/W, W = bh²/6; deflection ∝ 1/(EI), I = bh³/12; 40 × 10 mm: W = 666.7 and 2666.7 mm³, ratio 4; I = 3333.3 and 53333.3 mm⁴, ratio 16. Corner case: line of thought from G. H. Hardy, A Course of Pure Mathematics, 3rd ed. (1921), §98 and §111, gutenberg.org/ebooks/38769, public domain in the US; Hardy's year of death not yet checked, so nothing translated or quoted. Taken: having learnt that differentiable implies continuous, the reader asks about the converse; it fails, first at a corner, then without one (x sin(1/x)). The student who could not find an example follows a real request on the Reference Desk, Mathematics, June 2006 (CC BY-SA 4.0, situation only). Changed: max(x, 0) for his intersecting lines; wording new. Checked: max(x,0) continuous at 0 with δ = ε; difference quotients 0 on the left, 1 on the right; x sin(1/x) with value 0 at 0 is continuous there (|x sin(1/x)| ≤ |x|), quotient sin(1/h) has no limit. Limit case: line of thought from Hardy, same book, §97, p.206–207 (not translated, as above). Taken: the limit does not depend on the value at the point, which may not exist; the reader's objection that such examples are artificial, answered with ones that arise naturally. Changed: his examples replaced by (x² − 9)/(x − 3) and the derivative quotient of x² at 3; the objection is the student's; the true-or-false and the wrong answer are added. Checked: (x² − 9)/(x − 3) = x + 3 for x ≠ 3, limit 6; ((3 + h)² − 9)/h = 6 + h for h ≠ 0, limit 6, undefined at h = 0. -->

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

### Logic: a statement in place of a reading

> **学生：** $\forall x\,\exists y\,P(x,y)$ 和 $\exists y\,\forall x\,P(x,y)$ 等价吗？
>
> **导师：** 把 $P(x,y)$ 读成“$x$ 喜欢 $y$”：前一句是每个人都有喜欢的人，后一句是有一个人被所有人喜欢。
>
> **学生：** 这个例子我知道……我想要的是严格的回答，到底等不等价，能不能推。
>
> **导师：** 不等价。一个方向成立：$\exists y\,\forall x\,P(x,y)$ 推出 $\forall x\,\exists y\,P(x,y)$，因为 $\exists y\,\forall x$ 给出的那个 $y$，对每个 $x$ 都可以拿来用。反方向不成立，反例：论域取整数，$P(x,y)$ 取 $y>x$。$\forall x\,\exists y\,(y>x)$ 为真，取 $y=x+1$；$\exists y\,\forall x\,(y>x)$ 为假，不管 $y$ 是多少，取 $x=y$ 就不成立。区别在于：$\forall x\,\exists y$ 里的 $y$ 可以随 $x$ 变，$\exists y\,\forall x$ 要同一个 $y$ 对所有 $x$ 都成立。

The student's notation already said what they wanted, and the reading answered a question they had not asked. The reply that worked states the answer, proves the direction that holds and gives a counterexample in the student's symbols. A student taking analysis could be told next that pointwise and uniform convergence differ by exactly this swap.

### Structural engineering: a usable statement first

> **学生：** 一根木条截面 40 mm × 10 mm，立着放比平放结实多了。材料力学里一般的规律是什么？直接给能用的式子。
>
> **导师：** 同样的力下弯多少，看截面的惯性矩
>
> $$I=\frac{bh^3}{12}$$
>
> $h$ 是截面顺着受力方向的那条边，$b$ 是另一条边。下沉量和 $EI$ 成反比，$E$ 是材料的弹性模量。平放 $h=10$，$I\approx3333\ \text{mm}^4$；立着 $h=40$，$I\approx53333\ \text{mm}^4$，弯的程度只有平放的 1/16。
>
> **学生：** 我说的结实是能承受多大的力才断，不是弯多少。
>
> **导师：** 那要看另一个量，截面模量
>
> $$W=\frac{bh^2}{6}$$
>
> 截面上最大的弯曲应力是 $\sigma=M/W$，$M$ 是那里的弯矩。$\sigma$ 到了材料的强度就断，所以能承受的弯矩和 $W$ 成正比。平放 $W\approx667\ \text{mm}^3$，立着 $W\approx2667\ \text{mm}^3$，是平放的 4 倍。条件是断之前材料一直是弹性的；木头大致如此，钢会先屈服，要另算。
>
> 记一个比例：立着和平放比，断的力差 $40/10=4$ 倍，弯的程度差它的平方，16 倍。

"结实" covers two quantities, and the first answer took the wrong one. The student's correction named which, and the second statement came in the same form: the formula, what each letter is, the condition, and their own piece of wood. Where $bh^2/6$ comes from is a derivation, given if they ask (B2).

### Analysis: an instance that tests the picture

The student has just proved that a function differentiable at a point is continuous there.

> **学生：** 反过来呢？连续能推出可导吗？我想找个反例，找了半天没找到。
>
> **导师：** 推不出。最简单的反例是 $f(x)=\max(x,0)$ 在 $0$ 处。连续：要 $|f(x)-f(0)|<\varepsilon$，因为 $|f(x)|\le|x|$，取 $\delta=\varepsilon$ 就够。不可导：差商 $\dfrac{f(h)-f(0)}{h}$ 在 $h<0$ 时是 $0$，$h>0$ 时是 $1$，没有极限。图像在 $0$ 处是一个折角。
>
> **学生：** 那是不是只要没有折角，连续就能可导？
>
> **导师：** 也不是。$g(x)=x\sin\frac1x$，补上 $g(0)=0$。它在 $0$ 连续，因为 $|g(x)|\le|x|$；差商是 $\dfrac{g(h)}{h}=\sin\frac1h$，在 $-1$ 和 $1$ 之间来回摆，没有极限。它在 $0$ 附近没有折角，而是越来越密地来回摆动。可导的定义只问差商有没有极限，没有极限的样子不止折角一种。

The first counterexample left the student with a new picture, that a corner is what stops a derivative, and the second instance tested that picture. Both were checked against the definitions the student already had, not against how the graphs look.

### Calculus: a true-or-false after the definition

> **学生：** 下周考分析，把 $x\to a$ 时函数极限的定义完整写一遍。
>
> **导师：** $\lim_{x\to a}f(x)=L$ 是说：对任意 $\varepsilon>0$，存在 $\delta>0$，使得只要 $0<|x-a|<\delta$，就有 $|f(x)-L|<\varepsilon$。这里 $f$ 在 $a$ 附近有定义，$a$ 本身除外。
>
> 判断一句，看看定义在管什么：$\dfrac{x^2-9}{x-3}$ 在 $x=3$ 处没有定义，所以 $x\to3$ 时它没有极限。
>
> **学生：** 对，分母是 0，代不进去。
>
> **导师：** 不对。定义里写着 $0<|x-3|$，$3$ 这一点从来不查。$x\ne3$ 时它等于 $x+3$，所以极限是 6。
>
> **学生：** 这是先约分凑出来的吧，正常的题会这样吗？
>
> **导师：** 很常见，每一个导数都是这样。$x^2$ 在 $3$ 处的导数是 $\lim_{h\to0}\dfrac{(3+h)^2-9}{h}$，这个式子在 $h=0$ 处永远没有定义，$h\ne0$ 时等于 $6+h$，极限是 6。常见的连续函数，极限正好等于那一点的值，所以两者容易被当成一回事。

The definition came first and whole. The statement then drew out a picture of the limit that reciting the definition would have left hidden. When the student called the example contrived, the answer was a case they will meet in every derivative.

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
