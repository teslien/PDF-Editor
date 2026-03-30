import os
import uuid
from flask import Flask, render_template, request, jsonify, send_from_directory
import fitz  # PyMuPDF
import re
import json
import zipfile
import csv
import io

app = Flask(__name__)
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['OUTPUT_FOLDER'] = 'outputs'
app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024  # Increased to 500MB to allow bulk uploading many PDFs

# Ensure directories exist
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs(app.config['OUTPUT_FOLDER'], exist_ok=True)

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/upload', methods=['POST'])
def upload_file():
    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400
    if file and file.filename.lower().endswith('.pdf'):
        filename = f"{uuid.uuid4().hex}_{file.filename}"
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(filepath)
        return jsonify({'success': True, 'filename': filename})
    return jsonify({'error': 'Invalid file type. Only PDF allowed.'}), 400

@app.route('/uploads/<filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

@app.route('/outputs/<filename>')
def output_file(filename):
    return send_from_directory(app.config['OUTPUT_FOLDER'], filename)

def mask_number(text):
    """
    Replaces all digits with 'X' except the last 4 digits.
    Ignores non-digit characters.
    """
    # Extract only digits to count
    digit_chars = [c for c in text if c.isdigit()]
    if len(digit_chars) <= 4:
        return text # Don't mask if 4 or fewer digits
    
    masked_result = []
    digit_count = len(digit_chars)
    digit_seen = 0
    
    for char in text:
        if char.isdigit():
            if digit_seen < digit_count - 4:
                masked_result.append('X')
            else:
                masked_result.append(char)
            digit_seen += 1
        else:
            masked_result.append(char)
            
    return "".join(masked_result)

@app.route('/process', methods=['POST'])
def process_pdf():
    data = request.json
    filename = data.get('filename')
    boxes = data.get('boxes', []) # List of {page: int, rect: [x0, y0, x1, y1]}
    
    if not filename:
        return jsonify({'error': 'Filename missing'}), 400
        
    input_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    output_filename = f"edited_{filename}"
    output_path = os.path.join(app.config['OUTPUT_FOLDER'], output_filename)
    
    if not os.path.exists(input_path):
        return jsonify({'error': 'File not found'}), 404
        
    try:
        doc = fitz.open(input_path)
        
        for box in boxes:
            page_num = box.get('page')
            # The rect from frontend might need scaling, assuming it's in PDF coordinates
            # rect is [x0, y0, x1, y1]
            rect_coords = box.get('rect')
            if page_num is None or not rect_coords:
                continue
                
            page = doc[page_num]
            rect = fitz.Rect(rect_coords)
            
            # Extract text within the rect
            words = page.get_text("words") # list of [x0, y0, x1, y1, "word", block_no, line_no, word_no]
            
            # Find words that intersect with our bounding box
            intersecting_words = []
            for w in words:
                w_rect = fitz.Rect(w[:4])
                if w_rect.intersects(rect):
                    intersection = w_rect & rect
                    overlap_area = intersection.width * intersection.height
                    word_area = w_rect.width * w_rect.height
                    box_area = rect.width * rect.height
                    
                    w_center = fitz.Point(w_rect.x0 + w_rect.width/2, w_rect.y0 + w_rect.height/2)
                    
                    # Include word if:
                    # 1. The exact center of the word is inside the bounding box OR
                    # 2. At least 30% of the word is inside the bounding box OR
                    # 3. The bounding box covers a significant portion of the word
                    # This prevents extracting words from the line above/below that barely touch the box
                    if rect.contains(w_center) or (overlap_area / word_area > 0.3) or (overlap_area / box_area > 0.5):
                        intersecting_words.append((w_rect, w[4]))
            
            if not intersecting_words:
                print(f"No text found in box: {rect_coords}")
                continue
                
            # Sort words reading order (y then x) roughly
            intersecting_words.sort(key=lambda item: (round(item[0].y0 / 5) * 5, item[0].x0))
            
            # Combine text and preserve original spacing as much as possible
            original_text = ""
            for i, (w_rect, text) in enumerate(intersecting_words):
                if i > 0:
                    prev_rect = intersecting_words[i-1][0]
                    # If there's a significant gap between words, add a space
                    if w_rect.x0 - prev_rect.x1 > 2:
                        original_text += " "
                original_text += text
            
            print(f"Extracted text: '{original_text}'")
            
            # Count the digits before proceeding
            digit_count = sum(c.isdigit() for c in original_text)
            print(f"Number of digits found: {digit_count}")
            
            # We should only mask if there are digits to mask
            if digit_count > 0:
                masked_text = mask_number(original_text)
                print(f"Masked text: '{masked_text}'")
                
                if original_text != masked_text:
                    # Redact the whole box where the text was
                    union_rect = intersecting_words[0][0]
                    for w_rect, _ in intersecting_words[1:]:
                        union_rect |= w_rect
                        
                    page.add_redact_annot(union_rect, fill=(1, 1, 1))
                    page.apply_redactions()
                    
                    # Insert the new masked text
                    fontsize = 7
                    # Try to use a sans-serif font like Open Sans (helv is a built-in sans-serif in PDFs)
                    # PyMuPDF built-in fonts: 'helv', 'tiro', 'cour', 'symb', 'zadb'
                    page.insert_text(
                        (union_rect.x0, union_rect.y1 - union_rect.height * 0.2), 
                        masked_text,
                        fontsize=fontsize,
                        fontname="helv",  # Standard sans-serif font
                        color=(0.5, 0.5, 0.5)  # Gray color
                    )
                        
        doc.save(output_path)
        doc.close()
        
        return jsonify({'success': True, 'output_url': f'/outputs/{output_filename}'})
    except Exception as e:
        print(f"Error processing PDF: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/bulk_process', methods=['POST'])
def bulk_process():
    folder_name = request.form.get('folder_name')
    boxes_json = request.form.get('boxes', '[]')
    files = request.files.getlist('files')
    
    if not folder_name:
        return jsonify({'error': 'Folder name missing'}), 400
        
    try:
        all_boxes = json.loads(boxes_json) # Expected: List of lists of rects
    except:
        return jsonify({'error': 'Invalid boxes format'}), 400
        
    if not all_boxes:
        return jsonify({'error': 'No boxes provided'}), 400
        
    if not files or files[0].filename == '':
        return jsonify({'error': 'No files provided'}), 400

    # Create target folder
    target_dir = os.path.join(app.config['OUTPUT_FOLDER'], folder_name)
    os.makedirs(target_dir, exist_ok=True)
    
    try:
        for i, file in enumerate(files):
            if file and file.filename.lower().endswith('.pdf'):
                # Read PDF from memory
                file_bytes = file.read()
                doc = fitz.open(stream=file_bytes, filetype="pdf")
                
                # Get the specific boxes for this file
                file_rects = all_boxes[i] if i < len(all_boxes) else []
                
                # Iterate over ALL pages
                for page_num in range(len(doc)):
                    page = doc[page_num]
                    
                    # Filter boxes meant for this specific page
                    page_rects = [box['rect'] for box in file_rects if box.get('page', 0) == page_num]
                    
                    for rect_coords in page_rects:
                        rect = fitz.Rect(rect_coords)
                        words = page.get_text("words")
                        
                        intersecting_words = []
                        for w in words:
                            w_rect = fitz.Rect(w[:4])
                            if w_rect.intersects(rect):
                                intersection = w_rect & rect
                                overlap_area = intersection.width * intersection.height
                                word_area = w_rect.width * w_rect.height
                                box_area = rect.width * rect.height
                                
                                w_center = fitz.Point(w_rect.x0 + w_rect.width/2, w_rect.y0 + w_rect.height/2)
                                
                                if rect.contains(w_center) or (overlap_area / word_area > 0.3) or (overlap_area / box_area > 0.5):
                                    intersecting_words.append((w_rect, w[4]))
                        
                        if not intersecting_words:
                            continue
                            
                        intersecting_words.sort(key=lambda item: (round(item[0].y0 / 5) * 5, item[0].x0))
                        
                        original_text = ""
                        for i, (w_rect, text) in enumerate(intersecting_words):
                            if i > 0:
                                prev_rect = intersecting_words[i-1][0]
                                if w_rect.x0 - prev_rect.x1 > 2:
                                    original_text += " "
                            original_text += text
                            
                        digit_count = sum(c.isdigit() for c in original_text)
                        
                        if digit_count > 0:
                            masked_text = mask_number(original_text)
                            if original_text != masked_text:
                                union_rect = intersecting_words[0][0]
                                for w_rect, _ in intersecting_words[1:]:
                                    union_rect |= w_rect
                                    
                                page.add_redact_annot(union_rect, fill=(1, 1, 1))
                                page.apply_redactions()
                                
                                fontsize = 7
                                page.insert_text(
                                    (union_rect.x0, union_rect.y1 - union_rect.height * 0.2), 
                                    masked_text,
                                    fontsize=fontsize,
                                    fontname="helv",
                                    color=(0.5, 0.5, 0.5)
                                )
                
                # Save processed file to target directory
                output_path = os.path.join(target_dir, file.filename)
                doc.save(output_path)
                doc.close()
                
        # Create a zip file for download
        zip_filename = f"{folder_name}.zip"
        zip_path = os.path.join(app.config['OUTPUT_FOLDER'], zip_filename)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, _, filenames in os.walk(target_dir):
                for file in filenames:
                    file_path = os.path.join(root, file)
                    zipf.write(file_path, arcname=file)
                    
        return jsonify({
            'success': True, 
            'folder_path': os.path.abspath(target_dir),
            'zip_url': f'/outputs/{zip_filename}'
        })
    except Exception as e:
        print(f"Error in bulk process: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/fill')
def fill_page():
    return render_template('fill.html')

@app.route('/process_fill', methods=['POST'])
def process_fill_pdf():
    data = request.json
    filename = data.get('filename')
    boxes = data.get('boxes', []) # List of {page: int, rect: [x0, y0, x1, y1], text: string}
    
    if not filename:
        return jsonify({'error': 'Filename missing'}), 400
        
    input_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    output_filename = f"filled_{filename}"
    output_path = os.path.join(app.config['OUTPUT_FOLDER'], output_filename)
    
    if not os.path.exists(input_path):
        return jsonify({'error': 'File not found'}), 404
        
    try:
        doc = fitz.open(input_path)
        
        for box in boxes:
            page_num = box.get('page')
            rect_coords = box.get('rect')
            fill_text = box.get('text', '')
            
            if page_num is None or not rect_coords:
                continue
                
            page = doc[page_num]
            rect = fitz.Rect(rect_coords)
            
            # Redact the box area
            page.add_redact_annot(rect, fill=(1, 1, 1))
            page.apply_redactions()
            
            # Insert the new text
            fontsize = 7
            page.insert_text(
                (rect.x0 + 2, rect.y1 - rect.height * 0.2), 
                fill_text,
                fontsize=fontsize,
                fontname="helv",
                color=(0.5, 0.5, 0.5)
            )
                        
        doc.save(output_path)
        doc.close()
        
        return jsonify({'success': True, 'output_url': f'/outputs/{output_filename}'})
    except Exception as e:
        print(f"Error processing PDF: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/bulk_fill', methods=['POST'])
def bulk_fill():
    folder_name = request.form.get('folder_name')
    boxes_json = request.form.get('boxes', '[]')
    files = request.files.getlist('files')
    
    if not folder_name:
        return jsonify({'error': 'Folder name missing'}), 400
        
    try:
        all_boxes = json.loads(boxes_json)
    except:
        return jsonify({'error': 'Invalid boxes format'}), 400
        
    if not all_boxes:
        return jsonify({'error': 'No boxes provided'}), 400
        
    if not files or files[0].filename == '':
        return jsonify({'error': 'No files provided'}), 400

    target_dir = os.path.join(app.config['OUTPUT_FOLDER'], folder_name)
    os.makedirs(target_dir, exist_ok=True)
    
    try:
        for i, file in enumerate(files):
            if file and file.filename.lower().endswith('.pdf'):
                file_bytes = file.read()
                doc = fitz.open(stream=file_bytes, filetype="pdf")
                file_rects = all_boxes[i] if i < len(all_boxes) else []
                
                for page_num in range(len(doc)):
                    page = doc[page_num]
                    page_rects = [box for box in file_rects if box.get('page', 0) == page_num]
                    
                    for box_data in page_rects:
                        rect = fitz.Rect(box_data['rect'])
                        fill_text = box_data.get('text', '')
                        
                        page.add_redact_annot(rect, fill=(1, 1, 1))
                        page.apply_redactions()
                        
                        fontsize = 7
                        page.insert_text(
                            (rect.x0 + 2, rect.y1 - rect.height * 0.2), 
                            fill_text,
                            fontsize=fontsize,
                            fontname="helv",
                            color=(0.5, 0.5, 0.5)
                        )
                
                output_path = os.path.join(target_dir, file.filename)
                doc.save(output_path)
                doc.close()
                
        zip_filename = f"{folder_name}.zip"
        zip_path = os.path.join(app.config['OUTPUT_FOLDER'], zip_filename)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, _, filenames in os.walk(target_dir):
                for file in filenames:
                    file_path = os.path.join(root, file)
                    zipf.write(file_path, arcname=file)
                    
        return jsonify({
            'success': True, 
            'folder_path': os.path.abspath(target_dir),
            'zip_url': f'/outputs/{zip_filename}'
        })
    except Exception as e:
        print(f"Error in bulk fill process: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/json_to_csv')
def json_to_csv_page():
    return render_template('json_to_csv.html')

@app.route('/api/convert_json_csv', methods=['POST'])
def convert_json_csv():
    try:
        data_str = request.json.get('data')
        if not data_str:
            return jsonify({'error': 'No JSON data provided'}), 400
        
        try:
            parsed_data = json.loads(data_str)
        except json.JSONDecodeError as e:
            return jsonify({'error': f'Invalid JSON format: {str(e)}'}), 400
        
        # If it's a single dictionary, wrap it in a list
        if isinstance(parsed_data, dict):
            parsed_data = [parsed_data]
        elif not isinstance(parsed_data, list):
            return jsonify({'error': 'JSON must be an object {} or a list of objects [{}]'}), 400
            
        if len(parsed_data) == 0:
            return jsonify({'error': 'JSON array is empty'}), 400
            
        # Extract all unique keys across all objects to form the CSV header
        headers = []
        for item in parsed_data:
            if isinstance(item, dict):
                for key in item.keys():
                    if key not in headers:
                        headers.append(key)
                        
        if not headers:
            return jsonify({'error': 'No valid keys found in JSON objects'}), 400
            
        # Generate the CSV in memory
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=headers)
        writer.writeheader()
        
        for item in parsed_data:
            if isinstance(item, dict):
                # We need to make sure we only write keys that are in the headers
                row = {k: v for k, v in item.items() if k in headers}
                writer.writerow(row)
                
        csv_string = output.getvalue()
        
        return jsonify({'success': True, 'csv': csv_string})
    except Exception as e:
        print(f"Error converting JSON to CSV: {e}")
        return jsonify({'error': str(e)}), 500

if __name__ == '__main__':
    app.run(debug=True, port=5000)