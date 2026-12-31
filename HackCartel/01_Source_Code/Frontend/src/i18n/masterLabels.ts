import type { Language } from "./translations";

type LocalizedCategoryLabel = {
  category: string;
  subcategory: string;
};

/**
 * Display-only Hindi and Marathi labels for the 30 master categories (`C001`-`C030`).
 * Backend `category_id` remains the authoritative value sent in API requests.
 */
const categoryLabels: Record<string, Record<"hi" | "mr", LocalizedCategoryLabel>> = {
  C001: {
    hi: { category: "सड़कें और बुनियादी ढांचा", subcategory: "गड्ढे / क्षतिग्रस्त सड़कें" },
    mr: { category: "रस्ते आणि पायाभूत सुविधा", subcategory: "खड्डे / खराब रस्ते" },
  },
  C002: {
    hi: { category: "सड़कें और बुनियादी ढांचा", subcategory: "फुटपाथ क्षति" },
    mr: { category: "रस्ते आणि पायाभूत सुविधा", subcategory: "फूटपाथचे नुकसान" },
  },
  C003: {
    hi: { category: "जल आपूर्ति", subcategory: "पाइपलाइन लीकेज" },
    mr: { category: "पाणीपुरवठा", subcategory: "पाइपलाइन गळती" },
  },
  C004: {
    hi: { category: "जल आपूर्ति", subcategory: "अनियमित जल आपूर्ति" },
    mr: { category: "पाणीपुरवठा", subcategory: "अनियमित पाणीपुरवठा" },
  },
  C005: {
    hi: { category: "जल आपूर्ति", subcategory: "पानी की गुणवत्ता संबंधी समस्या" },
    mr: { category: "पाणीपुरवठा", subcategory: "पाण्याच्या गुणवत्तेची तक्रार" },
  },
  C006: {
    hi: { category: "स्वच्छता और कचरा प्रबंधन", subcategory: "कचरा संग्रहण न होना" },
    mr: { category: "स्वच्छता आणि कचरा व्यवस्थापन", subcategory: "कचरा उचलला न जाणे" },
  },
  C007: {
    hi: { category: "स्वच्छता और कचरा प्रबंधन", subcategory: "खुले में कचरा डालना" },
    mr: { category: "स्वच्छता आणि कचरा व्यवस्थापन", subcategory: "उघड्यावर कचरा टाकणे" },
  },
  C008: {
    hi: { category: "जल निकासी और बाढ़", subcategory: "बंद नाली" },
    mr: { category: "निचरा आणि पूर", subcategory: "बंद गटार / नाली" },
  },
  C009: {
    hi: { category: "स्ट्रीट लाइट और बिजली", subcategory: "स्ट्रीट लाइट खराब होना" },
    mr: { category: "पथदिवे आणि वीज", subcategory: "पथदिवा बंद असणे" },
  },
  C010: {
    hi: { category: "स्ट्रीट लाइट और बिजली", subcategory: "खुले तार / विद्युत खतरा" },
    mr: { category: "पथदिवे आणि वीज", subcategory: "उघड्या तारा / विजेचा धोका" },
  },
  C011: {
    hi: { category: "सार्वजनिक स्वास्थ्य सेवाएं", subcategory: "प्राथमिक स्वास्थ्य केंद्र सुविधा समस्या" },
    mr: { category: "सार्वजनिक आरोग्य सेवा", subcategory: "आरोग्य केंद्रातील सुविधा समस्या" },
  },
  C012: {
    hi: { category: "सार्वजनिक स्वास्थ्य सेवाएं", subcategory: "असुरक्षित सार्वजनिक स्वच्छता स्थिति" },
    mr: { category: "सार्वजनिक आरोग्य सेवा", subcategory: "असुरक्षित सार्वजनिक स्वच्छता स्थिती" },
  },
  C013: {
    hi: { category: "राजस्व और भूमि अभिलेख", subcategory: "प्रमाणपत्र / अभिलेख सेवा में देरी" },
    mr: { category: "महसूल आणि भूमी अभिलेख", subcategory: "प्रमाणपत्र / अभिलेख सेवेस विलंब" },
  },
  C014: {
    hi: { category: "राजस्व और भूमि अभिलेख", subcategory: "भूमि अभिलेख सुधार अनुरोध" },
    mr: { category: "महसूल आणि भूमी अभिलेख", subcategory: "भूमी अभिलेख दुरुस्ती विनंती" },
  },
  C015: {
    hi: { category: "ग्रामीण नागरिक सेवाएं", subcategory: "ग्राम पंचायत सेवा समस्या" },
    mr: { category: "ग्रामीण नागरी सेवा", subcategory: "ग्रामपंचायत सेवा समस्या" },
  },
  C016: {
    hi: { category: "नगर नागरिक सेवाएं", subcategory: "सार्वजनिक उद्यान / स्थान रखरखाव" },
    mr: { category: "नगर नागरी सेवा", subcategory: "सार्वजनिक उद्यान / ठिकाण देखभाल" },
  },
  C017: {
    hi: { category: "महिला और बाल कल्याण", subcategory: "महिला सुरक्षा / उत्पीड़न संबंधी चिंता" },
    mr: { category: "महिला आणि बालकल्याण", subcategory: "महिला सुरक्षा / छळ तक्रार" },
  },
  C018: {
    hi: { category: "महिला और बाल कल्याण", subcategory: "बाल सुरक्षा / संरक्षण संबंधी चिंता" },
    mr: { category: "महिला आणि बालकल्याण", subcategory: "बाल सुरक्षा / संरक्षण तक्रार" },
  },
  C019: {
    hi: { category: "सामाजिक कल्याण", subcategory: "कल्याणकारी योजना आवेदन में देरी" },
    mr: { category: "सामाजिक कल्याण", subcategory: "कल्याणकारी योजना अर्जास विलंब" },
  },
  C020: {
    hi: { category: "शिक्षा", subcategory: "सरकारी स्कूल बुनियादी ढांचा समस्या" },
    mr: { category: "शिक्षण", subcategory: "शासकीय शाळा पायाभूत सुविधा समस्या" },
  },
  C021: {
    hi: { category: "परिवहन", subcategory: "बस स्टॉप / सार्वजनिक परिवहन सुविधा समस्या" },
    mr: { category: "वाहतूक", subcategory: "बस स्थानक / सार्वजनिक वाहतूक सुविधा समस्या" },
  },
  C022: {
    hi: { category: "कृषि", subcategory: "कृषि विस्तार सेवा अनुरोध" },
    mr: { category: "कृषी", subcategory: "कृषी विस्तार सेवा विनंती" },
  },
  C023: {
    hi: { category: "कृषि", subcategory: "सिंचाई सहायता / नहर रखरखाव" },
    mr: { category: "कृषी", subcategory: "सिंचन सहाय्य / कालवा देखभाल" },
  },
  C024: {
    hi: { category: "पशुपालन", subcategory: "पशु चिकित्सा सेवा उपलब्धता समस्या" },
    mr: { category: "पशुसंवर्धन", subcategory: "पशुवैद्यकीय सेवा उपलब्धता समस्या" },
  },
  C025: {
    hi: { category: "खाद्य और नागरिक आपूर्ति", subcategory: "राशन दुकान सेवा शिकायत" },
    mr: { category: "अन्न आणि नागरी पुरवठा", subcategory: "रेशन दुकान सेवा तक्रार" },
  },
  C026: {
    hi: { category: "सार्वजनिक सुरक्षा", subcategory: "धमकी / तत्काल सार्वजनिक सुरक्षा चिंता" },
    mr: { category: "सार्वजनिक सुरक्षा", subcategory: "धमकी / तात्काळ सार्वजनिक सुरक्षा चिंता" },
  },
  C027: {
    hi: { category: "आपदा प्रबंधन", subcategory: "स्थानीय बाढ़ / तूफान क्षति" },
    mr: { category: "आपत्ती व्यवस्थापन", subcategory: "स्थानिक पूर / वादळाचे नुकसान" },
  },
  C028: {
    hi: { category: "जिला समन्वय", subcategory: "गलत विभाग में भेजी गई शिकायत" },
    mr: { category: "जिल्हा समन्वय", subcategory: "चुकीच्या विभागात पाठवलेली तक्रार" },
  },
  C029: {
    hi: { category: "जिला समन्वय", subcategory: "बार-बार अनसुलझी नागरिक समस्या" },
    mr: { category: "जिल्हा समन्वय", subcategory: "वारंवार न सुटलेली नागरी समस्या" },
  },
  C030: {
    hi: { category: "सार्वजनिक स्वास्थ्य सेवाएं", subcategory: "गोपनीय चिकित्सा सेवा पहुंच चिंता" },
    mr: { category: "सार्वजनिक आरोग्य सेवा", subcategory: "गोपनीय वैद्यकीय सेवा प्रवेश चिंता" },
  },
};

export function getLocalizedCategoryLabel(
  categoryId: string,
  fallbackCategory: string,
  fallbackSubcategory: string,
  language: Language,
): LocalizedCategoryLabel {
  if (language === "en") {
    return { category: fallbackCategory, subcategory: fallbackSubcategory };
  }
  return (
    categoryLabels[categoryId]?.[language] ?? {
      category: fallbackCategory,
      subcategory: fallbackSubcategory,
    }
  );
}
