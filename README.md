# agen-personal

Asisten AI pribadi di Telegram: menjelaskan post X, mencatat tugas dari chat atau dokumen, dan mengingatkan sampai direspons.

## Alur agent (LangGraph)
'''mermaid
    ---
    config:
    flowchart:
        curve: linear
    ---
    graph TD;
            __start__([<p>__start__</p>]):::first
            panggil_llm(panggil_llm)
            konfirmasi(konfirmasi)
            jalankan_tool(jalankan_tool)
            __end__([<p>__end__</p>]):::last
            __start__ --> panggil_llm;
            jalankan_tool --> panggil_llm;
            konfirmasi -.-> __end__;
            konfirmasi -.-> jalankan_tool;
            panggil_llm -.-> __end__;
            panggil_llm -.-> konfirmasi;
            classDef default fill:#f2f0ff,line-height:1.2
            classDef first fill-opacity:0
            clSassDef last fill:#bfb6fc
'''

Tool yang mengubah data selalu berhenti di node `konfirmasi` (`interrupt()`) dan menunggu tombol dari user.