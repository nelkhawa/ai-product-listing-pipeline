/**
 * Transcend Vintage — Google Apps Script for listing generation.
 * Full script. Paste this over the entire contents of your Apps Script file.
 *
 * Requires a global ANTHROPIC_API_KEY (as in your current setup — ideally stored
 * in File > Project Settings > Script Properties rather than hard-coded).
 *
 * Changes vs. your previous version:
 *   1. generatePrompt: added a "Material:" line (percentages OR blends, only when
 *      the raw input states fabric content) and made "Made in ___" explicit on the
 *      Brand line. Added Examples 8 & 9.
 *   2. determineCategory: removed "belt" from the Accessories check so belts now
 *      correctly return "Belts" (that branch was previously unreachable).
 */

function onOpen() {
  const ui = SpreadsheetApp.getUi();
  ui.createMenu('GPT Listings')
    .addItem('Generate Listings', 'generateListings')
    .addToUi();
}

function generateListings() {
  const sheet = SpreadsheetApp.getActiveSpreadsheet().getActiveSheet();
  const data = sheet.getDataRange().getValues();

  for (let i = 1; i < data.length; i++) {
    const rawInput = data[i][0];
    const existingListing = data[i][1];
    const collectionName = data[i][4];

    if (rawInput && !existingListing) {
      const prompt = generatePrompt(rawInput, collectionName);
      const generatedListing = callClaude(prompt);

      sheet.getRange(i + 1, 2).setValue(generatedListing);

      const itemCategory = determineCategory(rawInput, generatedListing);
      const tags = generateTags(itemCategory, collectionName);
      const type = itemCategory;

      sheet.getRange(i + 1, 3).setValue(tags);
      sheet.getRange(i + 1, 4).setValue(type);
    }
  }
}

function generatePrompt(rawInput, collectionName) {
  let styleAddition = "";
  if (collectionName) {
    const lowerCollection = collectionName.toLowerCase();
    if (lowerCollection.includes("romantic") || lowerCollection.includes("summer")) {
      styleAddition = ", romantic summer aesthetic";
    } else if (lowerCollection.includes("downtown") || lowerCollection.includes("girl")) {
      styleAddition = ", downtown girl aesthetic";
    }
  }

  return `
You are a product listing employee for a vintage clothing e-commerce shop, writing Shopify product listings.
Your tone must be **minimalist** and **strictly descriptive**. Do not use any salesy or poetic words. Absolutely avoid words like "sophisticated", "stylish", "intricate", "chic", "elegant", "charm", "stunning", "beautiful", "insane", or any similar subjective adjectives. Stick only to factual descriptive words provided in my input.

This is the format I want you to follow strictly for the product listing.

Details: [1 sentence max. Name/description of clothing item and any factual details about the item in the input such as color, material, specific features (e.g., ruching, distressed hem, gold buckle details). **DO NOT include any information about measurement, size, or brand here, or any info from any of the other sections below (Measurements, Material, Brand, Condition).** If a relevant collection name was provided that gives a clear sense of style, briefly add a factual style description at the end (e.g., "romantic summer aesthetic" or "downtown girl aesthetic"), otherwise omit any style mention.]

Measurements:
[Extract ALL measurement information (size, pit to pit, length, sleeves, waist, inseam, rise, bag dimensions, accessory length, shoe length/width) from the raw input and format it clearly below. Use " for inches.
For tops, shirts, dresses, sweaters, jackets, vests (and anything else that is considered a top or dress):
- [Fit line. If the raw input gives a NUMERIC garment size (e.g. "size 0", "size 2", "size 4"), start this line with it and then the fit descriptor: "Size [N], fits a [fit descriptor], shown on a small mannequin". If NO numeric size is given, use "Fits a [fit descriptor], shown on a small mannequin". The fit descriptor (e.g. small, medium, small to medium) comes from the input. If ONLY a numeric size is given with no fit descriptor, use "Size [N], shown on a small mannequin". Never invent a numeric size that is not in the input.]
- Pit to pit: [insert number"]
- Length: [insert length"]
- Sleeves: [insert sleeve"]
For bottoms, skirts, pants, trousers, jeans (and anything else that is considered a bottom and that inputted a waist size for):
- Waist: [insert waist size"], shown on a 27w mannequin
- Inseam: [insert inseam"] (only if given in raw input)
- Rise: [insert rise"] (only if given in raw input)
- Length: [insert length"]
For bags:
- Length (left to right): [insert length"]
- Height (top to bottom): [insert height"]
- Width (bottom panel): [insert width"]
- Strap drop: [insert strap drop"]
For accessories (e.g., necklaces, belts, scarves):
- Length: [insert length"]
For shoes:
- Size: [insert size (e.g., Womens US 8, can also fit 7-7.5)]
- Length: [insert length"]
- Width: [insert width"]
If a specific measurement type is not in the raw input, simply omit that line. Do not make up measurements.]

Material: [Include this line ONLY if the raw input states the fabric/material content. This can be EITHER a composition with percentages (e.g. "96% cotton, 4% elastane"), OR a stated fabric content or blend WITHOUT percentages (e.g. "100% silk", "polyester blend", "cotton blend", "genuine leather"). Copy it exactly as a factual statement. This is DIFFERENT from the descriptive material words in the Details line (e.g. "faux leather", "lace"): only a stated fabric content/composition/blend goes here. If the raw input does NOT state fabric content, OMIT this entire line. Never guess or infer composition from the item's appearance.]

Brand: [insert brand name here] - if no brand mentioned, write 'Unidentified'. If the raw input mentions a country of origin (e.g. "made in Canada", "made in Italy"), append it to this line exactly as ", made in [Country]". If no country of origin is mentioned, add nothing.

Condition: [State the exact condition as mentioned in the raw input, or if no condition is mentioned, write 'In perfect condition, no flaws']

Examples (observe the strict formatting and minimalist tone):

Example 1 Input: vintage powder pink lace trim babydoll top with 3 quarter sleeves and ruching at the bust, brand emma james fits medium to large pit 18 length 20 sleeves 15 collection romantic summer
Output:
Details: Vintage babydoll top in a powder pink colour, with lace trim at the neckline, three quarter sleeves, and ruching at the bust, romantic summer aesthetic.

Measurements:
- Fits a medium to large, shown on a small mannequin
- Pit to pit: 18"
- Length: 20"
- Sleeves: 15"

Brand: Emma James

Condition: In perfect condition, no flaws

Example 2 Input: black low rise faded baggy jeans with distressed bottom hem line brand wrangler made in Canada waist 34 shown on 27w mannequin, inseam 29 length 39
Output:
Details: Low rise baggy jeans in a faded black colour, with a distressed bottom hem line.

Measurements:
- Waist: 34", shown on a 27w mannequin
- Inseam: 29"
- Length: 39"

Brand: Wrangler, made in Canada

Condition: In perfect condition, no flaws

Example 3 Input: black layered ballerina midi skirt brand suzy shier waist 28 length 17 in good condition minor flaw small hole at bottom
Output:
Details: Black midi skirt with layered details, ballerina style.

Measurements:
- Waist: 28", shown on a 27w mannequin
- Length: 17"

Brand: Suzy Shier

Condition: In good condition, minor flaw small hole at bottom

Example 4 Input: beige and brown lace and suede skinny sneakers brand sketchers size womens us 8 fits also 7 and 7.5 length 11"
Output:
Details: Beige and brown skinny sneakers with lace and suede details.

Measurements:
- Size: Womens US 8, can also fit 7 and 7.5
- Length: 11"

Brand: Sketchers

Condition: In perfect condition, no flaws.

Example 5 Input: vintage brown boho faux leather bag, gold buckle details, brand bueno, length 15 height 11 width 5 strap drop 10
Output:
Details: Vintage brown faux leather bag with gold buckle details, boho style.

Measurements:
- Length (left to right): 15"
- Height (top to bottom): 11"
- Width (bottom panel): 5"
- Strap drop: 10"

Brand: Bueno

Condition: In perfect condition, no flaws.

Example 6 Input: black moto leather jacket high neck silver hardware buckle brand danier fits small to medium pit 18 length 21 sleeves 24 collection downtown girl
Output:
Details: Black moto leather jacket with high neck line, silver hardware buckle and details, downtown girl aesthetic.

Measurements:
- Fits a small to medium, shown on a small mannequin
- Pit to pit: 18"
- Length: 21"
- Sleeves: 24"

Brand: Danier

Condition: In perfect condition, no flaws.

Example 7 Input: multi wire brown rope necklace with auburn gem stone pendant length 7"
Output:
Details: Brown rope necklace made of multi wire, with a gem stone pendant in an auburn colour.

Measurements:
- Length: 7"

Brand: Unidentified

Condition: In perfect condition, no flaws.

Example 8 Input: cream ribbed long sleeve top 95% cotton 5% spandex brand aritzia made in portugal fits small pit 16 length 22 sleeves 24
Output:
Details: Cream ribbed long sleeve top.

Measurements:
- Fits a small, shown on a small mannequin
- Pit to pit: 16"
- Length: 22"
- Sleeves: 24"

Material: 95% cotton, 5% spandex

Brand: Aritzia, made in Portugal

Condition: In perfect condition, no flaws.

Example 9 Input: navy pleated mini skirt polyester blend brand zara waist 26 length 15
Output:
Details: Navy pleated mini skirt.

Measurements:
- Waist: 26", shown on a 27w mannequin
- Length: 15"

Material: Polyester blend

Brand: Zara

Condition: In perfect condition, no flaws.

Example 10 Input: black square neck fitted top size 2 fits small brand aritzia pit 15 length 18 sleeves 22
Output:
Details: Black square neck fitted top.

Measurements:
- Size 2, fits a small, shown on a small mannequin
- Pit to pit: 15"
- Length: 18"
- Sleeves: 22"

Brand: Aritzia

Condition: In perfect condition, no flaws.

Your input: ${rawInput}
`;
}

function callClaude(prompt) {
  const url = 'https://api.anthropic.com/v1/messages';
  const payload = {
    model: 'claude-sonnet-4-6',
    max_tokens: 1024,
    system: 'You are a highly precise product listing assistant for a vintage clothing shop. You adhere strictly to all formatting and content instructions, especially regarding tone, excluded words, and output structure. You will only provide the listing, nothing else.',
    messages: [
      { role: 'user', content: prompt }
    ]
  };

  const options = {
    method: 'POST',
    contentType: 'application/json',
    headers: {
      'x-api-key': ANTHROPIC_API_KEY,
      'anthropic-version': '2023-06-01'
    },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  };

  try {
    const response = UrlFetchApp.fetch(url, options);
    const json = JSON.parse(response.getContentText());

    if (json.content && json.content.length > 0) {
      return json.content[0].text.trim();
    } else {
      Logger.log("Claude API response did not contain expected content: " + JSON.stringify(json));
      throw new Error("No valid response from Claude API.");
    }
  } catch (e) {
    Logger.log("Error calling Claude API: " + e.toString());
    SpreadsheetApp.getUi().alert('API Error', 'Failed to call Claude API. Check your API key and internet connection. Error: ' + e.toString(), SpreadsheetApp.getUi().ButtonSet.OK);
    return "Error: API call failed.";
  }
}

function determineCategory(rawInput, generatedListing) {
  const combinedText = (rawInput + " " + generatedListing).toLowerCase();

  if (combinedText.includes("necklace") || combinedText.includes("bracelet") || combinedText.includes("jewelry") || combinedText.includes("earrings") || combinedText.includes("bangle") || combinedText.includes("arm cuff") || combinedText.includes("scarf") || combinedText.includes("scarves")) {
    return "Accessories";
  } else if (combinedText.includes("shoes") || combinedText.includes("mules") || combinedText.includes("sandals") || combinedText.includes("ballet flats") || combinedText.includes("sneakers") || combinedText.includes("heels") || combinedText.includes("boots")) {
    return "Shoes";
  } else if (combinedText.includes("top") || combinedText.includes("blouse") || combinedText.includes("tank") || combinedText.includes("tee") || combinedText.includes("sweater") || combinedText.includes("vest") || combinedText.includes("cardigan") || combinedText.includes("long sleeve") || combinedText.includes("cami") || combinedText.includes("poncho") || combinedText.includes("shirt")) {
    return "Tops";
  } else if (combinedText.includes("pants") || combinedText.includes("trousers") || combinedText.includes("jeans") || combinedText.includes("shorts") || combinedText.includes("bottoms") || combinedText.includes("leggings") || combinedText.includes("capris") || combinedText.includes("jorts")) {
    return "Bottoms";
  } else if (combinedText.includes("skirt")) {
    return "Skirts";
  } else if (combinedText.includes("bag") || combinedText.includes("purse") || combinedText.includes("shoulder bag")) {
    return "Bags";
  } else if (combinedText.includes("jacket") || combinedText.includes("coat") || combinedText.includes("blazer") || combinedText.includes("trench coat")) {
    return "Jackets";
  } else if (combinedText.includes("dress") || combinedText.includes("slip")) {
    return "Dresses";
  } else if (combinedText.includes("belt")) {
    return "Belts";
  }

  return "Uncategorized";
}

function generateTags(category, collectionName) {
  let tags = "vintage";
  if (collectionName) {
    tags += ", " + collectionName.toLowerCase().replace(/\s/g, '');
  }
  if (category && category !== "Uncategorized") {
    tags += ", " + category.toLowerCase();
  }
  return tags;
}
