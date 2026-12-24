<!-- 符号与术语首次使用提示。由 `plugin/tm/services/notation.py` 与 `notation_first_use.py` 拼进写作器 system。


节目录（按文件内顺序，均为 `<!-- prompt: <节名> -->` 的节名）：
`table_header`
`existing_detail`、`existing_item`、`recap_header`、`recap_intro`、`reused_header`、`reused_intro`
编辑注意：节正文里不能有以 `<!-- prompt:` 开头的行（会被当成下一节标记）；最后一节末尾多出的换行会被吞掉一个。
新符号的定义不在这里，术语首现的写法只在对话写作器核心提示词 `<clarity>` 一处。
-->

<!-- prompt: table_header -->
<!-- version: 2 -->
# Course notation
Use these symbols where the student has none of their own. Where a source excerpt writes one differently, state the correspondence once, where it first appears ("the textbook writes …; below, …").

<!-- prompt: existing_detail -->
<!-- version: 2 -->
 ({meaning})

<!-- prompt: existing_item -->
<!-- version: 2 -->
- {label}{detail}

<!-- prompt: recap_header -->
<!-- version: 2 -->
# Explained in earlier sessions of this course

<!-- prompt: recap_intro -->
<!-- version: 2 -->
The student has met these before. Use them without explaining them again, unless the student asks what one means.

<!-- prompt: reused_header -->
<!-- version: 2 -->
# Explained earlier in this conversation

<!-- prompt: reused_intro -->
<!-- version: 2 -->
These symbols were explained in an earlier turn of this conversation. Use them without explaining them again, unless the student asks what one means.
