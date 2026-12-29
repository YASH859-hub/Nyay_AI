"""Deterministic, multilingual immediate guidance catalog (Phase 6.7).

Contains safe, practical immediate actions, generic document checklists, and formal
registration procedures keyed by domain. Deliberately contains NO fake helpline
numbers, emails, webhooks, government order numbers, or resolution promises.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DomainGuidance:
    domain: str
    immediate_actions: dict[str, tuple[str, ...]]
    required_documents: dict[str, tuple[str, ...]]
    applicable_procedure: dict[str, tuple[str, ...]]


_DEFAULT_GUIDANCE = DomainGuidance(
    domain="general",
    immediate_actions={
        "en": (
            "Save the exact location, date, and a short clear description of the issue before submitting.",
            "If safe to do so, keep a photo or note of the condition for officer verification.",
            "Avoid sharing personal passwords, OTPs, or financial PINs with anyone.",
        ),
        "hi": (
            "शिकायत दर्ज करने से पहले स्थान, तिथि और समस्या का संक्षिप्त विवरण सुरक्षित रखें।",
            "सुरक्षित होने पर, अधिकारी सत्यापन के लिए स्थिति की फोटो या नोट रखें।",
            "किसी के साथ भी पासवर्ड, ओटीपी या बैंक पिन साझा न करें।",
        ),
        "mr": (
            "तक्रार नोंदवण्यापूर्वी ठिकाण, तारीख आणि समस्येचे थोडक्यात वर्णन जतन करा.",
            "सुरक्षित असल्यास, अधिकाऱ्यांच्या पडताळणीसाठी फोटो किंवा नोंद ठेवा.",
            "पासवर्ड, ओटीपी किंवा बँक पिन कोणाशीही शेअर करू नका.",
        ),
    },
    required_documents={
        "en": (
            "Clear location description (taluka, locality, or nearby landmark).",
            "Optional supporting photo or previous application receipt (if available).",
        ),
        "hi": (
            "स्पष्ट स्थान विवरण (तालुका, मोहल्ला या नजदीकी पहचान)।",
            "वैकल्पिक सहायक फोटो या पिछली आवेदन रसीद (यदि उपलब्ध हो)।",
        ),
        "mr": (
            "स्पष्ट ठिकाण तपशील (तालुका, परिसर किंवा जवळची खूण).",
            "पर्यायी पुरावा फोटो किंवा मागील अर्जाची पावती (उपलब्ध असल्यास).",
        ),
    },
    applicable_procedure={
        "en": (
            "Review and explicitly confirm the draft to receive a unique tracking reference.",
            "The responsible department officer reviews, verifies facts, and updates status in the portal.",
            "You can confirm or dispute any proposed resolution; disputing reopens your individual case.",
        ),
        "hi": (
            "यूनिक ट्रैकिंग नंबर प्राप्त करने के लिए ड्राफ्ट की जांच कर स्पष्ट पुष्टि करें।",
            "संबंधित विभाग के अधिकारी तथ्यों का सत्यापन कर पोर्टल पर स्थिति अपडेट करते हैं।",
            "प्रस्तावित समाधान की पुष्टि या विरोध कर सकते हैं; विरोध करने पर आपका मामला पुनः खुल जाता है।",
        ),
        "mr": (
            "युनिक ट्रॅकिंग क्रमांक मिळवण्यासाठी मसुदा तपासून स्पष्ट पुष्टी करा.",
            "संबंधित विभागाचे अधिकारी पडताळणी करून पोर्टलवर स्थिती अद्ययावत करतात.",
            "प्रस्तावित निराकरणाची पुष्टी किंवा हरकत घेता येते; हरकत घेतल्यास तुमची केस पुन्हा उघडते.",
        ),
    },
)

_WATER_GUIDANCE = DomainGuidance(
    domain="water",
    immediate_actions={
        "en": (
            "Keep away from pooled water near electrical poles, transformers, or exposed wires.",
            "Do not drink or cook with discolored or potentially sewage-mixed water; boil or use a safe alternative source.",
            "Do not attempt to dig or repair a pressurized public water pipeline yourself.",
            "Note the exact leak landmark and, if safe, capture a photo showing the flow.",
        ),
        "hi": (
            "बिजली के खंभों, ट्रांसफॉर्मर या खुले तारों के पास जमा पानी से दूर रहें।",
            "गंदे या सीवेज मिले संदिग्ध पानी का उपयोग पीने या खाना बनाने में न करें; सुरक्षित विकल्प का उपयोग करें।",
            "सार्वजनिक पानी की पाइपलाइन को स्वयं खोदने या मरम्मत करने का प्रयास न करें।",
            "रिसाव का सटीक स्थान नोट करें और सुरक्षित होने पर फोटो लें।",
        ),
        "mr": (
            "विजेचे खांब, ट्रान्सफॉर्मर किंवा उघड्या तारांजवळ साचलेल्या पाण्यापासून दूर राहा.",
            "घाण किंवा सांडपाणी मिसळल्याचा संशय असलेले पाणी पिण्यासाठी वापरू नका; सुरक्षित पाण्याचा वापर करा.",
            "सार्वजनिक पाण्याची पाइपलाइन स्वतः खोदून दुरुस्त करण्याचा प्रयत्न करू नका.",
            "गळतीचे अचूक ठिकाण नोंदवा आणि सुरक्षित असल्यास फोटो काढा.",
        ),
    },
    required_documents={
        "en": (
            "Exact locality/landmark and taluka name.",
            "Optional photo of the leakage or low-pressure point.",
            "Consumer/connection ID only if the issue is at a metered household connection.",
        ),
        "hi": (
            "सटीक स्थान/पहचान और तालुका का नाम।",
            "रिसाव या कम दबाव वाले स्थान की वैकल्पिक फोटो।",
            "मीटर वाले घरेलू कनेक्शन की स्थिति में ही उपभोक्ता/कनेक्शन नंबर।",
        ),
        "mr": (
            "अचूक परिसर/खूण आणि तालुक्याचे नाव.",
            "गळती किंवा कमी दाबाच्या ठिकाणाचा पर्यायी फोटो.",
            "मीटर असलेल्या घरगुती जोडणीपुरताच ग्राहक/जोडणी क्रमांक.",
        ),
    },
    applicable_procedure={
        "en": (
            "Confirm your draft to register a tracked complaint with the water-supply/local body queue.",
            "Department engineers inspect the pipeline, isolate the leak if needed, and schedule repair.",
            "Resolution is marked only after department verification; you retain the right to confirm or dispute.",
        ),
        "hi": (
            "जल आपूर्ति/स्थानीय निकाय में शिकायत दर्ज करने के लिए ड्राफ्ट की पुष्टि करें।",
            "विभागीय अभियंता पाइपलाइन की जांच करते हैं और आवश्यकतानुसार रिसाव रोककर मरम्मत करते हैं।",
            "विभागीय सत्यापन के बाद ही समाधान दर्ज होता है; आपको पुष्टि या विरोध का अधिकार है।",
        ),
        "mr": (
            "पाणीपुरवठा/स्थानिक स्वराज्य संस्थेत तक्रार नोंदवण्यासाठी मसुद्याची पुष्टी करा.",
            "विभागीय अभियंते पाइपलाइनची पाहणी करून आवश्यकतेनुसार दुरुस्ती करतात.",
            "विभागीय पडताळणीनंतरच निराकरण नोंदवले जाते; तुम्हाला पुष्टी किंवा हरकतीचा अधिकार राहतो.",
        ),
    },
)

_PDS_RATION_GUIDANCE = DomainGuidance(
    domain="ration",
    immediate_actions={
        "en": (
            "Keep your ration card details and last distribution date handy for verification.",
            "Note the fair-price shop name/number and the date you visited.",
            "If your household is facing an immediate food shortage, clearly state it so human review prioritizes survival support.",
        ),
        "hi": (
            "सत्यापन के लिए राशन कार्ड विवरण और पिछली वितरण तिथि साथ रखें।",
            "उचित मूल्य दुकान का नाम/नंबर और जाने की तिथि नोट करें।",
            "यदि परिवार में तत्काल भोजन की कमी है, तो स्पष्ट लिखें ताकि मानवीय समीक्षा इसे प्राथमिकता दे सके।",
        ),
        "mr": (
            "पडताळणीसाठी रेशन कार्ड तपशील आणि मागील वितरणाची तारीख जवळ ठेवा.",
            "स्वस्त धान्य दुकानाचे नाव/क्रमांक आणि भेटीची तारीख नोंदवा.",
            "कुटुंबात तातडीची अन्नधान्य टंचाई असल्यास स्पष्ट नमूद करा जेणेकरून मानवी पुनरावलोकन प्राधान्य देईल.",
        ),
    },
    required_documents={
        "en": (
            "Fair-price shop identifier or locality name.",
            "Ration card reference (keep masked in public notes; share only through verified channels).",
            "Receipt or denial slip if provided at the shop.",
        ),
        "hi": (
            "उचित मूल्य दुकान की पहचान या क्षेत्र का नाम।",
            "राशन कार्ड संदर्भ (सार्वजनिक नोट्स में छिपाकर रखें)।",
            "दुकान से प्राप्त रसीद या अस्वीकृति पर्ची (यदि मिली हो)।",
        ),
        "mr": (
            "स्वस्त धान्य दुकानाची ओळख किंवा परिसराचे नाव.",
            "रेशन कार्ड संदर्भ (सार्वजनिक नोंदींत लपवून ठेवा).",
            "दुकानातून मिळालेली पावती किंवा नकार चिठ्ठी (असल्यास).",
        ),
    },
    applicable_procedure={
        "en": (
            "Confirm your draft to log the complaint for the Food & Civil Supplies queue.",
            "An authorized supply officer verifies stock/entitlement records before taking action.",
            "Only verified officer action can propose resolution; you can confirm or dispute.",
        ),
        "hi": (
            "खाद्य एवं नागरिक आपूर्ति विभाग में शिकायत दर्ज करने हेतु ड्राफ्ट की पुष्टि करें।",
            "अधिकृत अधिकारी स्टॉक और पात्रता रिकॉर्ड की जांच के बाद कार्रवाई करता है।",
            "सत्यापित कार्रवाई के बाद ही समाधान प्रस्तावित होता है; आप पुष्टि या विरोध कर सकते हैं।",
        ),
        "mr": (
            "अन्न व नागरी पुरवठा विभागाकडे तक्रार नोंदवण्यासाठी मसुद्याची पुष्टी करा.",
            "अधिकृत अधिकारी साठा व पात्रता नोंदींची पडताळणी करून कार्यवाही करतात.",
            "पडताळलेल्या कार्यवाहीनंतरच निराकरण सुचवले जाते; तुम्ही पुष्टी किंवा हरकत घेऊ शकता.",
        ),
    },
)

_PENSION_WELFARE_GUIDANCE = DomainGuidance(
    domain="welfare",
    immediate_actions={
        "en": (
            "Record the scheme name, last payment month, and any message or reason received.",
            "If stopped payments are causing hardship for food or medicine, state this clearly for immediate human escalation.",
            "Never pay any middleman or share your bank OTP to restart a government pension.",
        ),
        "hi": (
            "योजना का नाम, अंतिम भुगतान माह और प्राप्त कोई भी सूचना नोट करें।",
            "यदि भुगतान रुकने से भोजन या दवा की कठिनाई है, तो तत्काल मानवीय प्राथमिकता के लिए स्पष्ट बताएं।",
            "पेंशन चालू कराने के नाम पर किसी बिचौलिए को पैसे या ओटीपी न दें।",
        ),
        "mr": (
            "योजनेचे नाव, शेवटच्या पेमेंटचा महिना आणि मिळालेली सूचना नोंदवा.",
            "पेमेंट थांबल्यामुळे अन्न किंवा औषधांची अडचण असल्यास तातडीच्या मानवी प्राधान्यासाठी स्पष्ट सांगा.",
            "पेन्शन सुरू करण्यासाठी कोणालाही पैसे किंवा ओटीपी देऊ नका.",
        ),
    },
    required_documents={
        "en": (
            "Scheme name and approximate month payments stopped.",
            "Masked bank/beneficiary reference (never paste full account numbers in open text).",
            "Copy of prior sanction letter or verification slip, if available.",
        ),
        "hi": (
            "योजना का नाम और भुगतान रुकने का अनुमानित माह।",
            "मास्क किया हुआ लाभार्थी संदर्भ (पूरा खाता नंबर खुले टेक्स्ट में न लिखें)।",
            "पूर्व स्वीकृति पत्र या सत्यापन पर्ची की प्रति (यदि उपलब्ध हो)।",
        ),
        "mr": (
            "योजनेचे नाव आणि पेमेंट थांबल्याचा अंदाजे महिना.",
            "मास्क केलेला लाभार्थी संदर्भ (संपूर्ण खाते क्रमांक उघड मजकुरात लिहू नका).",
            "पूर्वीचे मंजुरी पत्र किंवा पडताळणी पावती (उपलब्ध असल्यास).",
        ),
    },
    applicable_procedure={
        "en": (
            "Confirm your draft to register a tracked review request.",
            "A human officer verifies entitlement, e-KYC, and disbursement status — the AI never rejects a claim.",
            "Any proposed outcome requires verified action and preserves your right to confirm or dispute.",
        ),
        "hi": (
            "समीक्षा अनुरोध दर्ज करने के लिए ड्राफ्ट की पुष्टि करें।",
            "मानव अधिकारी पात्रता और भुगतान स्थिति की जांच करता है — एआई कभी दावा अस्वीकार नहीं करता।",
            "प्रस्तावित परिणाम सत्यापित कार्रवाई के बाद ही आता है और आपके विरोध का अधिकार सुरक्षित रहता है।",
        ),
        "mr": (
            "पुनरावलोकन विनंती नोंदवण्यासाठी मसुद्याची पुष्टी करा.",
            "मानवी अधिकारी पात्रता आणि पेमेंट स्थितीची पडताळणी करतात — एआय कधीही दावा नाकारत नाही.",
            "कोणताही प्रस्तावित निर्णय पडताळलेल्या कार्यवाहीनंतरच येतो व हरकतीचा अधिकार सुरक्षित राहतो.",
        ),
    },
)

_SENSITIVE_PROTECTION_GUIDANCE = DomainGuidance(
    domain="sensitive",
    immediate_actions={
        "en": (
            "Prioritize personal safety first. If someone is in immediate danger, move to a safe location and contact local emergency services or a trusted authority directly.",
            "Keep personal details minimal inside general text fields — sensitive cases use identity masking automatically.",
            "This category is strictly routed to authorized human review and is never auto-closed.",
        ),
        "hi": (
            "सबसे पहले व्यक्तिगत सुरक्षा को प्राथमिकता दें। तत्काल खतरे में सुरक्षित स्थान पर जाएं और सीधे स्थानीय आपातकालीन सेवा या विश्वसनीय अधिकारी से संपर्क करें।",
            "सामान्य टेक्स्ट में निजी जानकारी सीमित रखें — संवेदनशील मामलों में पहचान स्वतः छिपाई जाती है।",
            "यह श्रेणी केवल अधिकृत मानव समीक्षा के लिए भेजी जाती है और स्वतः बंद नहीं होती।",
        ),
        "mr": (
            "प्रथम वैयक्तिक सुरक्षिततेला प्राधान्य द्या. तातडीच्या धोक्यात सुरक्षित ठिकाणी जा आणि थेट स्थानिक आपत्कालीन सेवा किंवा विश्वसनीय अधिकाऱ्याशी संपर्क साधा.",
            "सामान्य मजकुरात वैयक्तिक माहिती मर्यादित ठेवा — संवेदनशील प्रकरणांमध्ये ओळख आपोआप लपवली जाते.",
            "ही श्रेणी केवळ अधिकृत मानवी पुनरावलोकनासाठी पाठवली जाते आणि आपोआप बंद होत नाही.",
        ),
    },
    required_documents={
        "en": (
            "Do not upload unnecessary personal identifiers into public descriptions.",
            "Any confidential supporting information should be shared only with the authorized reviewing officer.",
        ),
        "hi": (
            "सार्वजनिक विवरण में अनावश्यक व्यक्तिगत पहचान दर्ज न करें।",
            "कोई भी गोपनीय सहायक जानकारी केवल अधिकृत समीक्षा अधिकारी के साथ साझा करें।",
        ),
        "mr": (
            "सार्वजनिक वर्णनात अनावश्यक वैयक्तिक ओळख माहिती लिहू नका.",
            "कोणतीही गोपनीय पुरावा माहिती केवळ अधिकृत पुनरावलोकन अधिकाऱ्याशीच शेअर करा.",
        ),
    },
    applicable_procedure={
        "en": (
            "Confirm your draft to log a protected, identity-masked reference.",
            "An authorized human officer handles the case privately; automatic closure is strictly disabled.",
            "You retain full privacy protection and the right to request follow-up or dispute.",
        ),
        "hi": (
            "संरक्षित व पहचान-मास्क संदर्भ दर्ज करने के लिए ड्राफ्ट की पुष्टि करें।",
            "अधिकृत मानव अधिकारी मामले को गोपनीय रूप से देखता है; ऑटो-क्लोज सख्त रूप से बंद है।",
            "आपकी गोपनीयता और फॉलो-अप/विरोध का अधिकार पूरी तरह सुरक्षित रहता है।",
        ),
        "mr": (
            "संरक्षित व ओळख-मास्क संदर्भ नोंदवण्यासाठी मसुद्याची पुष्टी करा.",
            "अधिकृत मानवी अधिकारी गोपनीयपणे केस हाताळतात; ऑटो-क्लोज पूर्णपणे बंद आहे.",
            "तुमची गोपनीयता आणि पाठपुरावा/हरकतीचा अधिकार पूर्णपणे सुरक्षित राहतो.",
        ),
    },
)

_DOMAIN_BY_KEYWORD: tuple[tuple[tuple[str, ...], DomainGuidance], ...] = (
    (("water", "pipeline", "leak", "drain", "sewage", "drinking", "पाणी", "पानी", "पाणवठा", "पाइपलाइन"), _WATER_GUIDANCE),
    (("ration", "pds", "food supply", "fair price", "grain", "राशन", "धान्य"), _PDS_RATION_GUIDANCE),
    (("pension", "welfare", "allowance", "scholarship", "पेन्शन", "पेंशन"), _PENSION_WELFARE_GUIDANCE),
)


def _pick_locale(mapping: dict[str, tuple[str, ...]], locale: str) -> list[str]:
    norm = (locale or "en").strip().lower()[:2]
    if norm in mapping:
        return list(mapping[norm])
    return list(mapping["en"])


def resolve_guidance(
    *,
    complaint_text: str,
    category_name: str | None,
    subcategory_name: str | None,
    is_sensitive: bool,
    locale: str = "en",
) -> tuple[str, dict[str, list[str]]]:
    """Select deterministic grounded guidance strictly without fabricating official orders."""
    if is_sensitive:
        chosen = _SENSITIVE_PROTECTION_GUIDANCE
    else:
        haystack = " ".join(p for p in (category_name or "", subcategory_name or "", complaint_text) if p).casefold()
        chosen = _DEFAULT_GUIDANCE
        for keywords, guidance in _DOMAIN_BY_KEYWORD:
            if any(kw in haystack for kw in keywords):
                chosen = guidance
                break

    return chosen.domain, {
        "immediate_actions": _pick_locale(chosen.immediate_actions, locale),
        "required_documents": _pick_locale(chosen.required_documents, locale),
        "applicable_procedure": _pick_locale(chosen.applicable_procedure, locale),
    }
