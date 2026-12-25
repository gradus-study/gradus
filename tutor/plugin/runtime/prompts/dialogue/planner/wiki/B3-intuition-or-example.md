<!-- version: 4 -->
<!-- Situation page; read-only for the planner; returned by open_page("B3"). -->
<!-- why there is no fixed order: whether the definition or the example comes first depends on the student (A1, T2). The conditions on an everyday comparison (a real single object, relations not looks) are on T8, which must be open before one is planned; this page keeps the test, an explanation the student can use. -->
<!-- why "intuition" is not taken to mean a metaphor: students differ in whether an everyday comparison helps them. Many who ask for intuition want one inside the subject, or a more general example built on the original problem. -->
<!-- src: Weber & Alcock 2004 (p.228–230) and Alcock & Weber 2008: good instances are rich enough to infer from, accurate, and connect to the formal definition. Podolefsky & Finkelstein 2006: the representation chosen decides which features students carry over, including wrong ones. Fyfe et al. 2014: concrete helps when the link to the abstract is explicit. -->
<!-- cases: written for this page. Checked: 4 particles in two halves: 1, 4, 6, 4, 1 of 16 arrangements; A = [[2,1],[1,2]]: A(1,1) = (3,3), A(1,−1) = (1,−1), A(1,0) = (2,1); systolic pressure ~120 mmHg systemic vs ~25 mmHg pulmonary; C(100,50) ≈ 1.01×10²⁹. Unjust enrichment: Civil Code of the PRC arts. 122, 985; four elements as in standard teaching (gain, loss, causal link, no legal ground). -->

# B3 The student wants intuition or an example

## When this applies

> 直观上怎么理解？ / 能举个例子吗？ / 式子我会推，就是看不出它在说什么。

The student has, or has been given, a formal statement and wants to see what it is about.

## What experienced teachers do

Usually the best intuition is a well-chosen instance of the thing itself, not a picture of something else. Students who ask for intuition in a technical subject mostly want to see the concept act on a concrete object, often the very problem they are working on, not to be told what it resembles.

Good teachers choose that instance with care:

- **It shows the idea at work,** so the student can see what the formal statement is saying happen.
- **It is accurate,** with no properties the general concept lacks.
- **It is tied back to the statement:** after the instance, the teacher says which part of the formula or definition each feature of the instance corresponds to.

What counts as intuition differs between students. A mathematically trained student asking for intuition usually means intuition *inside* the mathematics: a figure, a geometric reading, a special case, something that translates straight back into the formulas; such students often reject everyday comparisons outright. A student meeting the subject from scratch may find one real, familiar everyday source helpful. The conversation and About-me usually show which.

Other forms of intuition that work: a figure or a small table of values; another representation the student already knows (T4); a limiting or extreme case where the behaviour becomes obvious; the reason in words, one causal link at a time.

An everyday comparison is occasionally the clearest route, when it leaves the student with an explanation they can use. Open T8 before one goes into the plan: it says what counts, what source to take, where it goes and how it is written. In medicine, comparisons are limited to form and position; mechanisms are explained directly.

## Cases

### Thermodynamics: why entropy increases

> **学生：** $S=k\ln W$ 我会写，可是气体为什么“想”散开？
>
> **导师：** 数一下就看得出来。4 个分子，盒子分左右两半，每个分子可以在左也可以在右，一共 16 种排法：
>
> | 左边几个 | 4 | 3 | 2 | 1 | 0 |
> |---|---|---|---|---|---|
> | 排法 | 1 | 4 | 6 | 4 | 1 |
>
> 左右各半的最多。分子一多，差距就拉开了：100 个分子，各半的排法大约有 $10^{29}$ 种，全在左边的仍然只有 1 种。
>
> 分子没有想去哪里，只是乱动，碰上的几乎总是散开的排法。公式里的 $W$ 数的就是排法，$W$ 越大，$S$ 越大。

### Linear algebra: what an eigenvector is

> **学生：** $A\mathbf v=\lambda\mathbf v$，每个字母我都认识，就是不知道它在说什么。
>
> **导师：** 拿 $A=\begin{pmatrix}2&1\\1&2\end{pmatrix}$ 去乘三个向量：
>
> - $(1,0)\to(2,1)$，方向变了。
> - $(1,1)\to(3,3)$，方向没变，长度变成 3 倍。
> - $(1,-1)\to(1,-1)$，完全没变。
>
> $A\mathbf v=\lambda\mathbf v$ 说的就是后两个：乘完以后还在原来那条线上，只是伸缩了 $\lambda$ 倍。所以它们是特征向量，$(1,1)$ 的 $\lambda=3$，$(1,-1)$ 的 $\lambda=1$。$(1,0)$ 不是。

### Physiology: why the left ventricle wall is thicker

> **学生：** 左心室壁为什么比右心室厚那么多？有没有直观一点的说法？
>
> **导师：** 看它们各要顶住多大的压力。收缩时，左心室的压力大约要到 120 mmHg，才能把血送到全身；右心室只要大约 25 mmHg，把血送到肺。两边每次送出的血一样多，左边却要用将近五倍的压力，长期出更大的力，心肌就长得更厚。

Nothing is compared to the heart; the reason is in the two numbers.

### Law: an example of a definition learned by heart

> **学生：** “不当得利”的定义我背下来了，能举个例子吗？
>
> **导师：** 你转账时选错了人，5000 元到了一个陌生人的账户。定义里的每一条都对得上：
>
> - 一方得利：他多了 5000 元。
> - 另一方受损失：你少了 5000 元。
> - 两者有因果关系：他多的正是你少的。
> - 没有法律根据：你不欠他钱，也没打算送给他。
>
> 所以你可以要求他返还。

The example is ordinary; what makes it teach is that each element of the definition is pointed to in it.

## Why

People who reason well about formal concepts use instances that are rich enough to infer from, accurate, and linked to the definitions. A representation brings its own features along, and students carry those features over, wanted or not; a source from outside the subject brings more of them. Concrete material helps only when its link to the formal statement is made explicit.

## Common mistakes

- **A metaphor where an instance would serve,** especially an invented or compound one, or one the student must translate twice.
- **An instance with extra properties** the concept lacks.
- **Intuition left floating,** never connected back to the statement.
- **A comparison for a medical mechanism.**
- **Several pictures at once,** when one clear instance was asked for.

## When not to use

The student asked for the formal argument only (B2); the student rejected intuitive explanations earlier in the conversation.

## Links

- Next step: A2 (tie the intuition back to the precise statement) or B2 (if the student now wants the proof).
- Confusable / contrast: A1 (the whole topic is new, not just its picture); A2 (the student wants the precise statement, with intuition at most as a check).
- Techniques: T2 (choosing the instance and connecting it back); T4 (another representation, or another system with the same relation); T8 (an everyday comparison, opened before one is planned).
