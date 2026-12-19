"""Live Ollama smoke test with a synthetic screenshot and no desktop actions."""
import io

from PIL import Image, ImageDraw

from models.ollama_client import OllamaVLM


def main():
    client = OllamaVLM()
    client.check_model()
    screen = Image.new("RGB", (640, 240), "white")
    draw = ImageDraw.Draw(screen)
    draw.text((40, 45), "First name", fill="black")
    draw.rectangle((40, 75, 600, 125), outline="blue", width=2)
    draw.line((52, 85, 52, 115), fill="black")
    png = io.BytesIO()
    screen.save(png, "PNG")
    result = client.next_action(
        png.getvalue(), "The First name field is focused. Type the candidate's first name.",
        {"first_name": "Alex"}, *screen.size,
    )
    action = result["action"]
    if action is None or action.action != "type" or action.text != "Alex":
        raise SystemExit(f"Expected a type action for Alex, got {result['error'] or action}")
    print(f"{client.model} returned {action.model_dump_json()} in {result['latency_s']:.1f}s")


if __name__ == "__main__":
    main()
