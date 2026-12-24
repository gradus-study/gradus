<!-- version: 9 -->
<!-- src: "introduce before use" means that, reading in order, every object the student meets has already been introduced; the student never has to fill a gap. Applies to terms, symbols, named results, abbreviations and objects alike. Mayer pre-training principle (d≈0.85): names and parts first, then the process. Hinds 1999; Nathan & Petrosino 2003: experts underestimate novice difficulty and reminders do not fix it (so notation facts come from code). Chi, Siler & Jeong 2004 (p.382–385): tutors assume students share their knowledge. VanLehn et al. 2003 (p.226): the definitions of a principle's terms are part of its key ideas; more key ideas, harder to learn. -->
<!-- cases: written for this page. Cauchy–Schwarz via p(t)=⟨u+tv,u+tv⟩ ≥ 0, discriminant ≤ 0. Loading dose = target concentration × Vd (intravenous). After 4–5 half-lives 94–97% of steady state; half-life 36 h gives 6–7.5 days. Normal mean with known variance: posterior precision = prior precision + n × data precision; 1/4 + 3/4 = 1. -->

# T1 Names and notation

Technique page. Situation pages link here: A1, A2, A6, D1, D3, and any page where a step needs a word or symbol the student has not used. It describes how to introduce terms and symbols; it does not say that an explanation should start with them.

## When it matters

The next thing to be said uses a word, symbol, abbreviation, named theorem or object that this student has not used themselves: not in the conversation, not in their own working, and not shown by their learning records or the courses in their About-me. Nor is it something that their field, their stage or the way they ask shows they learned long ago. Everyday words and words from school are never new, and the basic words that their own experiment or problem rests on count as learned. When it still cannot be told, the item is introduced. The measure is this student, not how standard the item is. The notation facts supplied each turn list what the student and the tutor have actually written.

When the student asks what a word in the tutor's last reply means, the situation is D1; this page helps with how to word the introduction.

## What experienced teachers do

They follow one principle: a student reading in order never meets an object that has not been introduced. Introducing means saying what it is in words the student already has, at or before the point where it is first used — in the same sentence, or immediately after a formula and before the formula is used in any reasoning.

Around that principle, good teachers do a few things consistently:

- **Only what this step needs.** The one symbol the next line uses, not the full notation of the chapter. Background definitions that the current step does not touch wait until they are needed.
- **Whose notation.** Notation the student already writes comes first: if they write $\sigma^2$, the explanation says $\sigma^2$. When the student is reading a particular book (they mentioned it, attached it, or it is their registered course material) and has not said they use other symbols, the teacher follows that book's notation and objects, since that is the page the student will go back to (A6). A book only the tutor has cited is not one the student is reading; there, the student's notation or the standard one of the subject is used. When the course or a source writes something differently from the notation kept, the teacher says once that the two mean the same thing and then keeps to one.
- **The order is decided elsewhere.** Whether a name comes before the student sees the thing, or after they have seen it work, depends on the student, not on the kind of concept: A1 and A2 describe how teachers decide. This page covers only how to introduce a name or symbol well once that choice is made. If the names come first, each part gets a short separate line in terms the student already has, and then the process runs through them without new names appearing midway. If the names come after, the thing is described in plain words while the student looks at it, and each name is attached to something already seen. Either way, no name or symbol is used in reasoning before it is given.
- **A missing prerequisite is supplied as far as the step needs it,** stated in its general form, and the conversation returns to the step. It does not become a lesson of its own unless the student asks.
- **A named result is stated, not just named.** Citing Heine–Cantor by name tells a student who has not met the theorem nothing; the teacher states what it says, in one line, at the point where it is used.

## Cases

### Statistics: one symbol, tied to the student's own

The student writes everything with standard deviations and is reading a chapter that uses precision. The page will stay in front of them, so $\tau$ cannot be avoided.

> **学生：** 正态分布的均值未知，观测的标准差 $\sigma$ 已知。书上说看的数据越多，后验就越窄，可是那一页全是 $\tau$，我看不懂。
>
> **导师：** 书上的 $\tau$ 叫精度（precision），就是方差的倒数：你写 $\sigma=2$，书上就写 $\tau=1/\sigma^2=1/4$。越窄，$\tau$ 越大。
>
> 书上那一行说的是：后验的精度 = 先验的精度 + 每个观测的精度之和。换成你的写法，先验标准差记作 $\sigma_0$，看了 $n$ 个数据：
>
> $$\frac1{\sigma_{\text{后验}}^2}=\frac1{\sigma_0^2}+\frac n{\sigma^2}$$
>
> $n$ 越大，右边越大，$\sigma_{\text{后验}}$ 就越小。比如 $\sigma_0=\sigma=2$，看 3 个数据，右边是 $\frac14+\frac34=1$，标准差从 2 降到 1。

$\tau$ is defined before the sentence that needs it, with the student's own number, and $\sigma$ stays throughout. $\sigma_0$ is new too, and is named in the line before the formula.

### Linear algebra: a tool the proof relies on

> **学生：** $|u\cdot v|\le|u|\,|v|$ 怎么证？
>
> **导师：** 先说一个要用的事实：二次函数 $at^2+bt+c$（$a>0$）如果处处不小于 0，那么 $b^2-4ac\le0$。否则它有两个不同的实根，在两根之间就是负的。
>
> $v=0$ 时两边都是 0。$v\ne0$ 时，对任意实数 $t$，$u+tv$ 的长度的平方不小于 0：
>
> $$(u+tv)\cdot(u+tv)=|v|^2t^2+2(u\cdot v)\,t+|u|^2\ge0$$
>
> 这是 $t$ 的二次函数，用刚才的事实：$4(u\cdot v)^2-4|u|^2|v|^2\le0$。移项，两边开方，就是要证的式子。

The fact about quadratics is stated with its reason before the proof needs it, so nothing is left for the student to fill in. Many books write $\langle u,v\rangle$ here; the student writes a dot, so the proof does too.

### Pharmacology: three names, given first

> **学生：** 有些药为什么第一次要给一个很大的负荷剂量？先把要用的术语列清楚，再讲。
>
> **导师：** 要用三个词：
>
> - 分布容积（volume of distribution）$V_d$：把体内的药全部溶在多少升液体里，浓度才等于血浆里测到的浓度。
> - 半衰期（half-life）$t_{1/2}$：血药浓度降到一半要多久。
> - 稳态（steady state）：每次给进去的药正好补上两次给药之间排掉的，浓度不再往上积。
>
> 每次都给一样的剂量，要过 4 到 5 个半衰期才接近稳态。如果 $t_{1/2}$ 是 36 小时，就要等大约一个星期。病情等不了，就先静脉给一次“目标浓度 $\times V_d$”，一次把整个分布容积填到目标浓度。以后每次只要补上排掉的那部分。

This student asked for the terms up front, and the explanation then uses only those three.

## Why

Experts systematically underestimate what a newcomer lacks, and telling the explainer to remember that the student is a beginner does not fix it; checking against what the student has actually written does. The definitions of a principle's terms are part of what has to be learned, so every unintroduced symbol adds to the load of the step itself. When several unfamiliar names arrive inside a process, the student has to learn the names and follow the process at once; separating the two, in whichever order suits the student, lowers that load.

## Common mistakes

- **Introducing after use**: the symbol appears in reasoning first and is explained a paragraph later, or never.
- **A glossary dump** at the start: every term of the topic, most of them not needed for this step.
- **Replacing the student's notation** with the textbook's without saying so, or using two notations for one thing.
- **Naming a theorem or abbreviation as if known.**
- **Over-introducing**: defining terms the student has already used correctly or has plainly learned, which reads as condescending and wastes the turn.
- **Turning a prerequisite into a detour** that never returns to the step.

## Links

- Used from: A1, A2, A6 (the course's notation against the student's), D1 (a term used before it was introduced), D3 (the student asks for their own notation).
- See also: T2 (tying each symbol of a definition to an instance).
