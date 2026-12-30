# MIT-licensed project file (not derived from DeepTutor sources).
"""A made-up 30-page lecture file, and whole-sentence questions with the page that answers each."""

from __future__ import annotations

import json

from deeptutor.services.rag import attachments
from deeptutor.services.rag.attachment_catalog import (
    _run_async,
    catalog,
    owned_document,
    register_original,
)
from deeptutor.services.rag.library_search_client import from_env
from tests._support.library_seed import _passage

ZH_PAGES = [
    "频谱泄漏来自对信号的有限长截断。截断相当于乘以矩形窗，能量会从真实频率扩散到旁边的频点。",
    "栅栏效应指离散傅里叶变换只能看到等间隔的频点，峰值落在两个频点之间时读数偏低。",
    "补零只增加频域的采样密度，不会提高物理分辨率；分辨率由记录长度决定。",
    "汉宁窗的旁瓣比矩形窗低，但主瓣更宽，所以相近的两个频率更难分开。",
    "奈奎斯特采样定理要求采样率高于最高频率的两倍，否则发生混叠。",
    "抗混叠滤波器放在采样之前，用来衰减高于折叠频率的成分。",
    "双线性变换把模拟滤波器映射到数字域，代价是频率轴发生非线性弯曲，需要预畸变。",
    "冲激响应不变法对冲激响应采样，因此带限不够好的滤波器会出现混叠。",
    "线性相位要求冲激响应对称，此时所有频率的群延迟相同，波形不会失真。",
    "收敛域是使变换级数绝对收敛的复平面区域，因果序列的收敛域在最外极点之外。",
    "重叠相加法把长序列分段，每段做快速卷积后把尾部相加。",
    "量化噪声通常按均匀分布处理，每增加一位字长，信噪比约改善六分贝。",
    "全通系统的幅度响应恒为一，只改变相位，零点与极点互为共轭倒数。",
    "最小相位系统的零点全部在单位圆内，其逆系统也稳定。",
    "抽取之前要先低通滤波，内插之后要滤除镜像频谱。",
]
EN_PAGES = [
    "Wavelet decomposition splits a record into coarse trends and fine details at each scale.",
    "The Kalman filter alternates a prediction from the model with a correction from the measurement.",
    "Autocorrelation of white noise is an impulse, because samples at different times are unrelated.",
    "The periodogram is inconsistent: its variance stays large however long the record grows.",
    "Welch averaging lowers variance by averaging segments, at the cost of coarser resolution.",
    "An adaptive equalizer updates its taps with the gradient of the squared error.",
    "Cepstral analysis separates the excitation of a voice from the resonance of the vocal tract.",
    "Matched filtering maximizes the output ratio of a known pulse in additive noise.",
    "Phase unwrapping removes jumps of two pi so that delay can be measured.",
    "The Hilbert transform produces an analytic companion with only positive frequencies.",
    "Polyphase structures move the filtering to the lower rate and save multiplications.",
    "Goertzel recursion evaluates a single bin cheaply and is popular in tone detection.",
    "Limit cycles are small oscillations caused by rounding inside a recursive structure.",
    "Beamforming delays the microphones of an array so that one direction adds in step.",
    "Echo cancellation subtracts an estimate of the loudspeaker path from the microphone.",
]
#: Every page is wrapped in ordinary connecting words, as in a real file.
ZH_FILLER = (
    "这一页我们来看一个问题：为什么会这样，什么是关键，应该怎么做。{}可以看到，这就是我们要说明的。"
)
EN_FILLER = "What is this about and why does it matter? In the following we explain how it is done. {} This is what you should know about it, and that is why it is here."
PAGES = [ZH_FILLER.format(text) for text in ZH_PAGES] + [EN_FILLER.format(t) for t in EN_PAGES]

ZH_QUESTIONS = {
    "什么是频谱泄漏": 0,
    "为什么对信号截断以后频谱会泄漏到别的频率上？": 0,
    "栅栏效应是怎么回事，为什么峰值会读低？": 1,
    "补零能不能提高频率分辨率": 2,
    "汉宁窗和矩形窗相比有什么好处和坏处": 3,
    "请问采样率要取多高才不会混叠": 4,
    "抗混叠滤波器应该放在哪里": 5,
    "双线性变换为什么需要预畸变呢": 6,
    "线性相位为什么要求冲激响应对称": 8,
    "怎么判断因果序列的收敛域在哪里": 9,
    "重叠相加法是怎么处理长序列的": 10,
    "字长增加一位信噪比能改善多少": 11,
    "全通系统的零点和极点有什么关系": 12,
    "为什么抽取之前要先做低通滤波": 14,
}
EN_QUESTIONS = {
    "What is wavelet decomposition?": 15,
    "How does the Kalman filter combine a prediction with a measurement?": 16,
    "Why is the autocorrelation of white noise an impulse?": 17,
    "Why is the periodogram not a consistent estimator?": 18,
    "What do we lose when we use Welch averaging?": 19,
    "How does an adaptive equalizer update its taps?": 20,
    "What is cepstral analysis used for in voice processing?": 21,
    "Why does matched filtering work well in noise?": 22,
    "Please explain what phase unwrapping is for": 23,
    "What does the Hilbert transform produce?": 24,
    "Why do polyphase structures save multiplications?": 25,
    "How can a limit cycle appear in a recursive filter?": 27,
    "How does beamforming pick out one direction?": 28,
    "How is the echo from the loudspeaker cancelled?": 29,
}
#: Chinese questions on the English pages, with the keywords the library's query writer would add.
CROSS_QUESTIONS = {
    "小波分解是把信号拆成什么": (15, "wavelet decomposition"),
    "卡尔曼滤波怎样把预测和测量结合起来": (16, "Kalman filter prediction correction"),
    "白噪声的自相关为什么是冲激": (17, "white noise autocorrelation impulse"),
    "周期图为什么不是一致估计": (18, "periodogram inconsistent variance"),
    "Welch 平均要付出什么代价": (19, "Welch averaging resolution"),
    "自适应均衡器怎么更新抽头系数": (20, "adaptive equalizer tap update"),
    "倒谱分析能把语音里的什么分开": (21, "cepstral analysis voice"),
    "匹配滤波为什么抗噪声好": (22, "matched filter noise"),
    "相位解卷绕是做什么用的": (23, "phase unwrapping"),
    "Hilbert 变换得到的是什么信号": (24, "Hilbert transform analytic signal"),
    "多相结构为什么省乘法": (25, "polyphase structure multiplications"),
    "极限环振荡是怎么来的": (27, "limit cycle oscillation recursive"),
    "波束形成怎么挑出一个方向": (28, "beamforming microphone array"),
    "回声消除是怎么做的": (29, "echo cancellation loudspeaker"),
}
OFF_TOPIC_QUESTIONS = (
    "光合作用是怎么进行的",
    "什么是边际效用",
    "What is the capital of France?",
    "How should I cook this?",
    "Why did they do that and what does it mean?",
)


def store_attachment(
    pages=PAGES,
    *,
    session_id="session-1",
    attachment_id="a1",
    state="parsed",
    name="lecture.pdf",
    **status,
) -> None:
    """Write the rows a finished parse of a long file leaves behind; ``status`` adds to its record."""
    # Register the same ownership and opaque service label as sent files.
    with catalog() as db:
        original = attachments.get_path_service().get_parse_cache_root() / f"{attachment_id}.pdf"
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(b"synthetic original")
        if owned_document(session_id, attachment_id) is None:
            register_original(
                db, session_id, attachment_id, name, "application/pdf", 18, "synthetic", original
            )
    document = owned_document(session_id, attachment_id)
    label = document["library_id"]
    passages = [
        {
            **_passage({"text": text}, label, name, "synthetic", index),
            "chunk_id": f"attachment:{attachment_id}:{index}:0",
            "metadata": {"attachment_id": attachment_id, "title": name},
        }
        for index, text in enumerate(pages)
    ]
    if state == "parsed" and passages:
        _run_async(
            lambda: from_env().add_document(
                {
                    "schema_version": "lib.add_document.v1",
                    "library_id": label,
                    "document_key": attachment_id,
                    "vector_enabled": False,
                    "passages": passages,
                }
            )
        )
    with attachments._database() as db:
        db.execute(
            "INSERT INTO attachment_parses VALUES (?, ?, ?)", (session_id, attachment_id, state)
        )
        db.execute(
            "INSERT INTO attachment_jobs VALUES (?, ?, ?, 'r', ?)",
            (
                session_id,
                attachment_id,
                name,
                json.dumps(
                    {
                        "state": state,
                        "passage_count": len(passages) if state == "parsed" else 0,
                        **status,
                    }
                ),
            ),
        )
