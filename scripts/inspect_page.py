import pymupdf

pdf_path = "/Users/Apple/Downloads/Hands-On Large Language Models_ Language Understanding.pdf"


with pymupdf.open(pdf_path) as pdf:
    page = pdf[21] 
    pix = page.get_pixmap(matrix=pymupdf.Matrix(1.5,1.5))
    pix.save("page_22.png")
    
print("Saved page_22.png")