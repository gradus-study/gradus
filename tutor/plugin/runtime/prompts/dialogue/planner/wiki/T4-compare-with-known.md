<!-- version: 2 -->
<!-- Technique page, opened only through links from situation pages; read-only for the planner; returned by open_page("T4"). -->
<!-- why the conditions: features of the source that do not apply are carried onto the target too, so the reply names where the comparison stops. "Same form of equation, and where it stops" beats bare substitution, which leads students to use the spring formula for any oscillation. Everyday metaphors are limited in the writer core, and medical mechanisms get none. -->
<!-- src: Gick & Holyoak 1983 (p.23–24, p.32–34): two isomorphic cases side by side with the shared structure written out transfer better (45% vs 21%). Podolefsky & Finkelstein 2006 (p.020101-4–5, -9): students carry features of the source, including ones that do not apply, onto the target; failure points must be named. Duit 1991 (p.655–657): misconceptions about the source are carried over. Richland & Simms 2015 (PDF p.5, p.7–8, p.10): keep both visible and aligned; side-by-side comparison beats sequential, except when the student has no footing in either representation; name where the analogy fails (Glynn TWA step 5). Brown & Clement 1989 for bridging. Textbooks put analogies neither before a definition nor inside a proof; those in engineering books are mostly same-field structural ones with a formula behind each pair. -->
<!-- excerpt: James Clerk Maxwell, "On Faraday's Lines of Force" (1855–56), in The Scientific Papers of James Clerk Maxwell, ed. W. D. Niven, Vol. I (Cambridge University Press, 1890), paper VIII, introduction, pp. 156–157. Public domain (Maxwell d. 1879; published 1856). Text from the Wikisource transcription ({{PD-old}}), checked against the scans. Changes: three omissions marked […]; italics dropped. Other cases are written for this page. -->
<!-- cases: checked: 4 FeS₂ + 11 O₂ → 2 Fe₂O₃ + 8 SO₂ (Fe 4, S 8, O 22). Outside a uniformly charged sphere E = kQ/r². (cos t, sin t)′ is the position turned by 90°. -->

# T4 Comparing with what the student already knows

Technique page. Situation pages link here: A4 (structure of a whole area), A8 (side-by-side distinctions), B3 (intuition through another representation), C3 (bridging cases). It describes how to make a comparison well, not when an explanation should contain one.

## When it is used

Putting the new thing next to something the student already holds, in one of two ways:

- **Another representation of the same object.** The student has learned a representation that shows the same object differently: a matrix for a linear system, a system of equations for a balanced reaction, a graph for an inequality, a truth table for a logical statement. This is not an analogy but the same mathematics written another way; students often ask for it.
- **A different system that obeys the same relation.** Two systems satisfy relations of the same form: heat conduction and inverse-square attraction, Coulomb's law and Newton's gravity, a mass–spring–damper and a series RLC circuit, $y''=-y$ and simple harmonic motion. The comparison is real because a formula stands behind each pair.

Use it only when the conversation, About-me or the learning records show the student knows the source; that the source is famous is not enough.

## What experienced teachers do

**For another representation,** the teacher states the object in its usual form first, then in one other representation the student has learned, and points out what the second form makes visible. One new representation per turn. If the student knows neither form well, teach one first; two unfamiliar forms side by side only double the load.

**For two systems with the same relation,** good teachers follow a recognisable order:

1. Put the two relations side by side, aligned (one block, two columns, or one under the other), so the student can see the shared form.
2. Say that the form is the same and under what conditions it holds.
3. Map the quantities, at most three pairs, each pair backed by the formula.
4. Name where the comparison stops: if the source has one visible feature that does not carry over, say which, and what follows from it. A general disclaimer ("this analogy is not perfect") does nothing; a specific failure point does.
5. Return to the target and restate the transferred result in the target's own terms and units.

The comparison comes after the target's definition, never inside a proof, and motivates or cross-checks the target's own reasoning rather than replacing it.

## Cases

**Maxwell on heat and attraction.** Maxwell follows the order above in a few sentences:

> The laws of the conduction of heat in uniform media appear at first sight among the most different in their physical relations from those relating to attractions. […] Yet we find that the mathematical laws of the uniform motion of heat in homogeneous media are identical in form with those of attractions varying inversely as the square of the distance. We have only to substitute source of heat for centre of attraction, flow of heat for accelerating effect of attraction at any point, and temperature for potential […].
>
> Now the conduction of heat is supposed to proceed by an action between contiguous parts of a medium, while the force of attraction is a relation between distant bodies […].

Same form and its condition, three pairs, one concrete difference. What remains is the return: a carried-over result is read as a law of heat, with no force in it.

**Electrostatics from gravity.**

> **学生：** 万有引力我很熟，球壳定理也会用。现在刚学库仑定律，能对照着讲吗？
>
> **导师：** 两条定律上下对齐写：
>
> $$F=G\,\frac{m_1m_2}{r^2}$$
> $$F=k\,\frac{|q_1q_2|}{r^2}$$
>
> 形式一样，都是两个点（或两个球对称的物体）之间的力和距离平方成反比；库仑定律还要求电荷静止。对应起来：质量对电荷，$G$ 对 $k$，引力场 $g$ 对电场 $E$。
>
> 有一处对不上：质量只有一种，电荷有正有负。所以引力总是相吸，电荷却是同号相斥、异号相吸，正负一样多时还会互相抵消。
>
> 球壳定理只用到平方反比，可以搬过来：电荷均匀分布的球，在球外产生的电场是 $E=kQ/r^2$，和全部电荷 $Q$ 集中在球心时一样。

Three pairs, one failure point, and a result stated in electrostatic terms at the end.

**Chemistry: a reaction written as equations.** The student's records show solving systems of linear equations, and nothing yet on vector spaces.

> **学生：** $\text{FeS}_2+\text{O}_2\to\text{Fe}_2\text{O}_3+\text{SO}_2$，我凑了半天配不平。有没有不靠凑的办法？
>
> **导师：** 有，把它写成你会解的方程组。设 $a\,\text{FeS}_2+b\,\text{O}_2\to c\,\text{Fe}_2\text{O}_3+d\,\text{SO}_2$，每种原子两边一样多，就是一个方程：
>
> - Fe：$a=2c$
> - S：$2a=d$
> - O：$2b=3c+2d$
>
> 四个未知数、三个方程，先取 $c=1$，得 $a=2$，$d=4$，$b=\frac{11}2$。系数要整数，全部乘 2：
>
> $$4\,\text{FeS}_2+11\,\text{O}_2\to2\,\text{Fe}_2\text{O}_3+8\,\text{SO}_2$$
>
> **学生：** 为什么可以全部乘 2？
>
> **导师：** 因为这三个方程的每一项都带一个未知数，比如 $a=2c$，两边同时乘 2 仍然成立。放到反应里，就是参加反应的量都加倍，比例不变。

It is the same reaction in a form the student already trusts, and the second form shows what trial and error hid: only the ratio is fixed. The words "null space" stay out; the student has not met them.

**When a correct comparison still misses.**

> **学生：** 为什么 $\sin$ 求导两次正好是 $-\sin$？我想知道数学上的原因。

A mass on a spring obeys the same equation, and answering with it gives right physics in place of the mathematics they asked for. Another representation of the same functions is what fits:

> **导师：** 看单位圆上匀速转动的点 $(\cos t,\sin t)$。它的速度和半径垂直，长度也是 1，就是把位置逆时针转 90°：$(-\sin t,\cos t)$。再求一次导，又转 90°，一共 180°，正好是位置的反方向：$(-\cos t,-\sin t)$。看第二个坐标，$\sin$ 求导两次就是 $-\sin$。

## Why

Two cases side by side with their common structure written out transfer much better than one case. But students also carry over features of the source that do not apply, and misunderstandings of the source come along too; a familiar source does not by itself make answers more correct. Naming the failure point, returning to the target's own terms, and using only a source the student knows keep the comparison from importing errors.

## Common mistakes

- **Bare substitution:** listing pairs without saying the form is shared and under what condition, so the student applies the source's formula where it does not hold.
- **More than three pairs,** or pairs matching appearances rather than relations.
- **A source the student has not learned,** or only half remembers. Teach the source first or choose another.
- **A comparison in place of the definition or inside a proof.**
- **A generic disclaimer instead of a failure point.**
- **Calling the target's quantities by the source's names** afterwards.

## When not to use

The student has not shown the source; the student rejected comparisons or other angles earlier; the student is in the middle of a proof or asked for the formal argument only; the similarity is only visual. In medicine, mechanisms (regulation, causal chains in physiology and pathophysiology) are explained directly, not by comparison; a physical law that applies directly is not an analogy and can be used as such (blood flow = pressure difference / resistance; the Nernst equation; $K_m$ and $V_{max}$ as parameters of one model). This page does not cover everyday metaphors (bringing in an unrelated everyday object); those are rare and limited by the writer.

## Links

- Used from: A4, A8, B3, C3.
- See also: T2 (a concrete case of the same thing is a different device from a second system).
