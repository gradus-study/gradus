<!-- version: 10 -->
<!-- src: "introduce before use" means that, reading in order, every object the student meets has already been introduced; the student never has to fill a gap. Applies to terms, symbols, named results, abbreviations and objects alike. Mayer pre-training principle (d≈0.85): names and parts first, then the process. Hinds 1999; Nathan & Petrosino 2003: experts underestimate novice difficulty and reminders do not fix it (so notation facts come from code). Chi, Siler & Jeong 2004 (p.382–385): tutors assume students share their knowledge. VanLehn et al. 2003 (p.226): the definitions of a principle's terms are part of its key ideas; more key ideas, harder to learn. -->
<!-- cases: Statistics case: moves from MIT OpenCourseWare 18.05 (Spring 2022), class 15 prep notes §7, ocw.mit.edu/courses/18-05-introduction-to-probability-and-statistics-spring-2022/, CC BY-NC-SA 4.0, situation and moves only; and S. P. Thompson, Calculus Made Easy, ch. 1, gutenberg.org/ebooks/33283, public domain in the US, Thompson's year of death not yet checked, so nothing translated. Taken: 18.05 writes the update once with reciprocals of variances, then gives the reciprocals short names to make it readable, and reads the posterior mean as a weighted average; Thompson gives a symbol a plain reading alongside its formal name. Changed: there no student brings their own σ to a book's τ, here the student does; symbols, numbers and wording new. Checked: posterior mean (μ₀/σ₀² + n x̄/σ²)/(1/σ₀² + n/σ²) = (τ₀μ₀ + nτx̄)/(τ₀ + nτ); σ₀ = 3, σ = 6, n = 12: 1/9 + 12/36 = 4/9, weights 1/4 and 3/4, 0.25·10 + 0.75·14 = 13, posterior sd √(9/4) = 1.5. Linear algebra case: line of thought from G. H. Hardy, A Course of Pure Mathematics, 3rd ed. (1921), ch. I, misc. example 10, p.37, and §63, gutenberg.org/ebooks/38769, public domain in the US, Hardy's year of death not yet checked, so nothing translated; the answer key that names the inequality without its content follows the Reference Desk reply cited on B2 (Mathematics, 2009 May 17, CC BY-SA 4.0, situation only). Taken: Cauchy–Schwarz from an identity checked by expanding, with a square subtracted, no quadratic-function fact needed; a result used in a proof is written out where it is used. Changed: the plane case only, (a² + b²)(c² + d²) − (ac + bd)² = (ad − bc)², in the student's dot notation. Checked: expansion by hand and on 1000 random quadruples. Chemistry case: line of thought from Michael Faraday, Experimental Researches in Electricity, vol. I, series VII, §661–666 (1834), gutenberg.org/ebooks/14986, public domain in the US, Faraday's year of death not yet checked, so nothing translated. Taken: the reader is about to follow electrolysis; the misleading old names are set aside, each new term gets a line or two, all are then used at once on one example, and only these are used. Changed: his lead chloride replaced by copper chloride solution with graphite electrodes; five terms; the student's mix-up of anion and cathode added. Checked: cathode on the negative terminal, reduction, Cu²⁺ + 2e⁻ → Cu; anode on the positive terminal, oxidation, 2Cl⁻ → Cl₂ + 2e⁻; cations move to the cathode, anions to the anode. -->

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

> **学生：** 正态均值的后验，书上写成 $\mu_{\text{后验}}=\dfrac{\tau_0\mu_0+n\tau\bar x}{\tau_0+n\tau}$。前面一直用的是 $\sigma$，这一页突然全是 $\tau$，看不懂
>
> **导师：** 先用你的 $\sigma$ 写一遍。先验是均值 $\mu_0$、标准差 $\sigma_0$ 的正态，观测的标准差 $\sigma$ 已知，看了 $n$ 个数据，平均是 $\bar x$：
>
> $$\mu_{\text{后验}}=\frac{\mu_0/\sigma_0^2+n\bar x/\sigma^2}{1/\sigma_0^2+n/\sigma^2}$$
>
> 到处都是“方差分之一”，书上就给它起了个名字：$\tau=1/\sigma^2$，叫精度（precision），可以读成“有多准”，方差越小，$\tau$ 越大。$\tau_0=1/\sigma_0^2$ 是先验的精度。把它们换进去，就是书上那一行。
>
> 换完再看，它是 $\mu_0$ 和 $\bar x$ 的加权平均，权重是各自的精度。比如 $\sigma_0=3$，$\sigma=6$，看 12 个数据：$\tau_0=\frac19$，$n\tau=\frac{12}{36}=\frac13$，数据占 $\frac34$，先验占 $\frac14$。$\mu_0=10$、$\bar x=14$ 时，后验均值是 13。后验的精度是两者相加，$\frac19+\frac13=\frac49$，标准差是 1.5。

The book's line is first written in the student's own symbols, so they see what $\tau$ stands for before they meet it; then the name, with a plain reading, and the book's line follows from it. $\mu_0$, $\sigma_0$ and $\bar x$ are new too, and are named in the sentence before the formula.

### Linear algebra: a tool the proof relies on

> **学生：** 参考答案就一句“由柯西–施瓦茨不等式，$|u\cdot v|\le|u|\,|v|$”。我们只学了平面向量，这个不等式说的到底是啥，怎么证？
>
> **导师：** 它说的就是这一行：两个向量点积的绝对值，不超过它们长度的乘积。
>
> 证明要用一个等式，把两边展开就能核对：
>
> $$(a^2+b^2)(c^2+d^2)-(ac+bd)^2=(ad-bc)^2$$
>
> 左边展开后 $a^2c^2$ 和 $b^2d^2$ 抵消，剩下 $a^2d^2+b^2c^2-2abcd$，正是右边。
>
> 设 $u=(a,b)$，$v=(c,d)$，那么 $|u|^2=a^2+b^2$，$|v|^2=c^2+d^2$，$u\cdot v=ac+bd$。等式右边是平方，不小于 0，所以 $(u\cdot v)^2\le|u|^2|v|^2$，两边开方，就是要证的式子。

The answer key named the result; the student needed what it says and why it holds. The identity is stated and checked before the proof uses it, so nothing is left for the student to fill in. They work in the plane and write a dot, so the proof does too.

### Chemistry: five names, given first

> **学生：** 电解这块阴极阳极我老搞混。先把要用的词列清楚，再讲氯化铜溶液通电是怎么回事
>
> **导师：** 要用五个词：
>
> - 电极：插进溶液、连着电源的导体，这里用石墨棒。
> - 阴极：接电源负极的电极，在它上面发生还原，也就是得到电子。
> - 阳极：接电源正极的电极，在它上面发生氧化，也就是失去电子。
> - 阳离子：带正电的离子。
> - 阴离子：带负电的离子。
>
> 氯化铜溶液里有阳离子 $\text{Cu}^{2+}$ 和阴离子 $\text{Cl}^-$。通电后 $\text{Cu}^{2+}$ 移向阴极，得到电子，析出铜：$\text{Cu}^{2+}+2e^-\to\text{Cu}$。$\text{Cl}^-$ 移向阳极，失去电子，放出氯气：$2\text{Cl}^-\to\text{Cl}_2\uparrow+2e^-$。
>
> **学生：** 等下，阴离子去的是阳极？我一直以为阴离子去阴极
>
> **导师：** 去阳极。电解时，名字里的“阴”“阳”说的是正负，不是同名的凑在一起：阴极接负极，带负电，吸过去的是带正电的阳离子。

This student asked for the terms up front; each got one line in words they already had, and the example then used only those five. The slip that followed came from the names themselves, and the reply corrected it with the definitions just given.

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
