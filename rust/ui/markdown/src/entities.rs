// Copyright 2015 Google Inc. All rights reserved.
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
// THE SOFTWARE.

//! Expansions of the entities people write: HTML 4's, the letters of Latin alphabets, arrows and the signs of a keyboard.
//!
//! Upstream carries all 2,125 names of HTML 5, 9 kB of every download. A name left out stays the words it is. They stand in one
//! text: a table of addresses weighs more than the names.

const ENTITIES: &str = "\
    AElig=Æ AMP=& Aacute=Á Abreve=Ă Acirc=Â Agrave=À Alpha=Α Aogon=Ą Aring=Å Atilde=Ã Auml=Ä Beta=Β COPY=© Cacute=Ć Ccaron=Č Ccedil=Ç Chi=Χ Dagger=‡ \
    Darr=↡ Dcaron=Ď Delta=Δ Dstrok=Đ ETH=Ð Eacute=É Ecaron=Ě Ecirc=Ê Egrave=È Eogon=Ę Epsilon=Ε Eta=Η Euml=Ë GT=> Gamma=Γ Gbreve=Ğ Hat=^ Hstrok=Ħ \
    Iacute=Í Icirc=Î Idot=İ Igrave=Ì Iota=Ι Iuml=Ï Kappa=Κ LT=< Lambda=Λ Larr=↞ Leftarrow=⇐ Leftrightarrow=⇔ Lstrok=Ł Mu=Μ Nacute=Ń Ncaron=Ň \
    NewLine=\u{000A} Ntilde=Ñ Nu=Ν OElig=Œ Oacute=Ó Ocirc=Ô Odblac=Ő Ograve=Ò Omega=Ω Omicron=Ο Oslash=Ø Otilde=Õ Ouml=Ö Phi=Φ Pi=Π Prime=″ Psi=Ψ \
    QUOT=\u{0022} REG=® Rarr=↠ Rcaron=Ř Rho=Ρ Rightarrow=⇒ Sacute=Ś Scaron=Š Scedil=Ş Sigma=Σ THORN=Þ Tab=\u{0009} Tau=Τ Tcaron=Ť Tcedil=Ţ Theta=Θ \
    Uacute=Ú Uarr=↟ Ucirc=Û Udblac=Ű Ugrave=Ù Upsilon=Υ Uring=Ů Uuml=Ü Xi=Ξ Yacute=Ý Yuml=Ÿ Zacute=Ź Zcaron=Ž Zdot=Ż Zeta=Ζ aacute=á abreve=ă acirc=â \
    acute=´ aelig=æ agrave=à alefsym=ℵ alpha=α amacr=ā amp=& and=∧ ang=∠ aogon=ą apos=' approx=≈ aring=å ast=* asymp=≈ atilde=ã auml=ä bdquo=„ because=∵ \
    beta=β bigstar=★ blacksquare=▪ bot=⊥ bottom=⊥ boxh=─ boxv=│ brvbar=¦ bsol=\u{005C} bull=• cacute=ć cap=∩ ccaron=č ccedil=ç cedil=¸ cent=¢ check=✓ \
    checkmark=✓ chi=χ circ=ˆ clubs=♣ colon=: comma=, commat=@ cong=≅ copy=© crarr=↵ cross=✗ cup=∪ curren=¤ dArr=⇓ dagger=† darr=↓ dash=‐ dcaron=ď deg=° \
    delta=δ diams=♦ divide=÷ dollar=$ downarrow=↓ dstrok=đ eacute=é ecaron=ě ecirc=ê egrave=è ell=ℓ emacr=ē empty=∅ emptyset=∅ emsp=\u{2003} \
    ensp=\u{2002} eogon=ę epsi=ε epsilon=ε epsiv=ϵ equals== equiv=≡ eta=η eth=ð euml=ë euro=€ excl=! exist=∃ female=♀ fnof=ƒ forall=∀ frac12=½ frac14=¼ \
    frac34=¾ frasl=⁄ gamma=γ gbreve=ğ ge=≥ geq=≥ grave=` gt=> hArr=⇔ half=½ harr=↔ hbar=ℏ hearts=♥ hellip=… hstrok=ħ hyphen=‐ iacute=í icirc=î iexcl=¡ \
    igrave=ì imacr=ī image=ℑ infin=∞ inodot=ı int=∫ iota=ι iquest=¿ isin=∈ iuml=ï kappa=κ lArr=⇐ lambda=λ lang=⟨ langle=⟨ laquo=« larr=← larrhk=↩ \
    lbrace={ lbrack=[ lceil=⌈ lcub={ ldquo=“ le=≤ leftarrow=← leftrightarrow=↔ leq=≤ lfloor=⌊ lowast=∗ lowbar=_ loz=◊ lpar=( lrm=\u{200E} lsaquo=‹ lsqb=[ \
    lsquo=‘ lstrok=ł lt=< macr=¯ male=♂ map=↦ mdash=— micro=µ middot=· minus=− mldr=… mu=μ nabla=∇ nacute=ń nbsp=\u{00A0} ncaron=ň ndash=– ne=≠ nearr=↗ \
    ni=∋ not=¬ notin=∉ nsub=⊄ ntilde=ñ nu=ν num=# nwarr=↖ oacute=ó ocirc=ô odblac=ő oelig=œ ograve=ò oline=‾ omacr=ō omega=ω omicron=ο oplus=⊕ or=∨ \
    ordf=ª ordm=º oslash=ø otilde=õ otimes=⊗ ouml=ö para=¶ part=∂ percnt=% period=. permil=‰ perp=⊥ phi=φ phone=☎ pi=π piv=ϖ plus=+ plusmn=± pm=± pound=£ \
    prime=′ prod=∏ prop=∝ psi=ψ quest=? quot=\u{0022} rArr=⇒ radic=√ rang=⟩ rangle=⟩ raquo=» rarr=→ rarrhk=↪ rarrw=↝ rbrace=} rbrack=] rcaron=ř rceil=⌉ \
    rcub=} rdquo=” real=ℜ reg=® rfloor=⌋ rho=ρ rightarrow=→ rlm=\u{200F} rpar=) rsaquo=› rsqb=] rsquo=’ sacute=ś sbquo=‚ scaron=š scedil=ş sdot=⋅ searr=↘ \
    sect=§ semi=; shy=\u{00AD} sigma=σ sigmaf=ς sim=∼ sol=/ spades=♠ squ=□ square=□ star=☆ starf=★ straightphi=ϕ sub=⊂ sube=⊆ sum=∑ sup=⊃ sup1=¹ sup2=² \
    sup3=³ supe=⊇ swarr=↙ szlig=ß tau=τ tcaron=ť tcedil=ţ there4=∴ therefore=∴ theta=θ thetasym=ϑ thickapprox=≈ thinsp=\u{2009} thorn=þ tilde=˜ times=× \
    top=⊤ trade=™ uArr=⇑ uacute=ú uarr=↑ ucirc=û udblac=ű ugrave=ù umacr=ū uml=¨ uparrow=↑ upsih=ϒ upsilon=υ uring=ů uuml=ü vArr=⇕ varr=↕ verbar=| vert=| \
    weierp=℘ xi=ξ xlarr=⟵ xmap=⟼ xrarr=⟶ yacute=ý yen=¥ yuml=ÿ zacute=ź zcaron=ž zdot=ż zeta=ζ zwj=\u{200D} zwnj=\u{200C}";

pub(crate) fn get_entity(bytes: &[u8]) -> Option<&'static str> {
    ENTITIES.split(' ').filter_map(|one| one.split_once('=')).find(|(name, _)| name.as_bytes() == bytes).map(|(_, value)| value)
}
