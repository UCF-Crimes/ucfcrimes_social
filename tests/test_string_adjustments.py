from string_adjustments import set_title_words, titlize


def test_titlize_keeps_title_words():
    set_title_words({"UCF": "UCF", "MCCULLOCH": "McCulloch"})
    assert titlize("MAIN CAMPUS UCF") == "Main Campus UCF"
    assert titlize("1200 MCCULLOCH RD") == "1200 McCulloch Rd"
    set_title_words({})
    assert titlize("MAIN CAMPUS UCF") == "Main Campus Ucf"
