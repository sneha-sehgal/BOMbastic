import { useEffect, useRef, useState } from "react";

type Obstacle = { x: number; sprite: string[] };
type GameState = {
  width: number;
  height: number;
  phase: "idle" | "running" | "over";
  distance: number;
  speed: number;
  jumpOffset: number;
  velocityY: number;
  groundOffset: number;
  obstacles: Obstacle[];
  legFrame: number;
};

const PIXEL = 4;
const DINO = [
  ".....1111111",
  "....111111111",
  "....111111111",
  "....111111111",
  "...1111111111",
  "...111111",
  "1111111111",
  "1111111111",
  "1111111111",
  "....1111",
];
const CACTI = [
  [
    "...1...",
    "...1...",
    ".1.111.",
    ".1.111.",
    ".11111.",
    "...1...",
    "...1...",
    "...1...",
  ],
  [
    "....1....",
    "....1....",
    "..1.11...",
    "..1.11...",
    "..11111..",
    "....1..1.",
    "....1..1.",
    "..1.11.1.",
    "..1.11.1.",
    "..111111.",
    "....1....",
    "....1....",
  ],
  [
    ".....1.....",
    ".....1.....",
    "..1..11....",
    "..1..11....",
    "..111111...",
    ".....1..1..",
    ".....1..1..",
    "...1.11.1..",
    "...1.11.1..",
    "...1111111.",
    ".....1.....",
    ".....1.....",
    ".....1.....",
    ".....1.....",
  ],
];

const DINO_WIDTH = Math.max(...DINO.map((row) => row.length)) * PIXEL;
const DINO_HEIGHT = DINO.length * PIXEL + PIXEL * 2;
const GRAVITY = 1600;
const JUMP_SPEED = -570;
const FORGIVENESS = 5;

export default function DinoGame() {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const gameRef = useRef<GameState>({
    width: 0,
    height: 0,
    phase: "idle",
    distance: 0,
    speed: 250,
    jumpOffset: 0,
    velocityY: 0,
    groundOffset: 0,
    obstacles: [],
    legFrame: 0,
  });
  const [bestScore, setBestScore] = useState(0);
  const [gameOver, setGameOver] = useState(false);

  useEffect(() => {
    const canvas = canvasRef.current;
    const context = canvas?.getContext("2d");
    if (!canvas || !context) return;

    const game = gameRef.current;
    let frameId = 0;
    let lastFrameTime = 0;
    const frameInterval = 1000 / 60;

    function drawPixelSprite(sprite: string[], x: number, y: number) {
      sprite.forEach((row, rowIndex) => {
        for (let column = 0; column < row.length; column += 1) {
          if (row[column] === "1") {
            context!.fillRect(x + column * PIXEL, y + rowIndex * PIXEL, PIXEL, PIXEL);
          }
        }
      });
    }

    function draw() {
      const { width, height } = game;
      if (!width || !height) return;

      context!.clearRect(0, 0, width, height);
      context!.fillStyle = "#0c0c10";
      context!.fillRect(0, 0, width, height);

      context!.fillStyle = "#39331a";
      for (let index = 0; index < 9; index += 1) {
        const x = (index * 113 + 31) % width;
        const y = 18 + (index * 29) % Math.max(20, height - 70);
        context!.fillRect(x, y, 3, 3);
      }

      const groundY = height - 22;
      context!.fillStyle = "#6b5d1f";
      context!.fillRect(0, groundY, width, 2);
      for (let index = 0; index < Math.ceil(width / 34) + 1; index += 1) {
        const x = (index * 34 - game.groundOffset) % width;
        context!.fillRect(x < 0 ? x + width : x, groundY + 6 + (index % 2) * 3, 7, 2);
      }

      const dinoX = 42;
      const dinoY = groundY - DINO_HEIGHT + game.jumpOffset;
      context!.fillStyle = "#ffe246";
      drawPixelSprite(DINO, dinoX, dinoY);
      context!.fillStyle = "#0c0c10";
      context!.fillRect(dinoX + 9 * PIXEL, dinoY + PIXEL, PIXEL, PIXEL);
      context!.fillStyle = "#ffe246";
      if (game.jumpOffset < -2) {
        context!.fillRect(dinoX + 5 * PIXEL, dinoY + DINO.length * PIXEL, PIXEL * 2, PIXEL);
        context!.fillRect(dinoX + 9 * PIXEL, dinoY + DINO.length * PIXEL, PIXEL * 2, PIXEL);
      } else {
        const legShift = game.legFrame ? PIXEL : 0;
        context!.fillRect(dinoX + 4 * PIXEL, groundY - PIXEL * 2, PIXEL * 2, PIXEL * 2 + legShift);
        context!.fillRect(dinoX + 8 * PIXEL, groundY - PIXEL * 2 - legShift, PIXEL * 2, PIXEL * 2 + legShift);
      }

      game.obstacles.forEach(({ x, sprite }) => {
        context!.fillStyle = "#ffe246";
        drawPixelSprite(sprite, x, groundY - sprite.length * PIXEL);
      });

      context!.fillStyle = "#ffe246";
      context!.font = "bold 12px ui-monospace, SFMono-Regular, Menlo, monospace";
      context!.textAlign = "right";
      context!.fillText(`SCORE ${String(Math.floor(game.distance / 10)).padStart(5, "0")}`, width - 14, 20);

      if (game.phase === "idle" || game.phase === "over") {
        context!.textAlign = "center";
        context!.font = "bold 13px ui-monospace, SFMono-Regular, Menlo, monospace";
        context!.fillText(
          game.phase === "over" ? "Game over - press space to restart" : "Press space or tap to start",
          width / 2,
          height / 2 - 2,
        );
      }
    }

    function update(delta: number) {
      if (game.phase !== "running") return;

      game.distance += game.speed * delta;
      game.speed = 250 + Math.min(Math.floor(game.distance / 10) * 0.35, 180);
      game.groundOffset = (game.groundOffset + game.speed * delta) % 34;
      game.legFrame = Math.floor(game.distance / 18) % 2;

      if (game.jumpOffset < 0 || game.velocityY < 0) {
        game.jumpOffset += game.velocityY * delta;
        game.velocityY += GRAVITY * delta;
        if (game.jumpOffset >= 0) {
          game.jumpOffset = 0;
          game.velocityY = 0;
        }
      }

      game.obstacles.forEach((obstacle) => {
        obstacle.x -= game.speed * delta;
      });
      game.obstacles = game.obstacles.filter((obstacle) => {
        const obstacleWidth = Math.max(...obstacle.sprite.map((row) => row.length)) * PIXEL;
        return obstacle.x + obstacleWidth > 0;
      });

      const lastObstacle = game.obstacles[game.obstacles.length - 1];
      const nextSpacing = 300 + Math.random() * 180;
      if (!lastObstacle || lastObstacle.x < game.width - nextSpacing) {
        game.obstacles.push({ x: game.width + 12, sprite: CACTI[Math.floor(Math.random() * CACTI.length)] });
      }

      const groundY = game.height - 22;
      const dinoTop = groundY - DINO_HEIGHT + game.jumpOffset;
      const dinoBox = {
        left: 42 + FORGIVENESS,
        right: 42 + DINO_WIDTH - FORGIVENESS,
        top: dinoTop + FORGIVENESS,
        bottom: dinoTop + DINO_HEIGHT - FORGIVENESS,
      };
      for (const obstacle of game.obstacles) {
        const obstacleWidth = Math.max(...obstacle.sprite.map((row) => row.length)) * PIXEL;
        const obstacleHeight = obstacle.sprite.length * PIXEL;
        const box = {
          left: obstacle.x + FORGIVENESS,
          right: obstacle.x + obstacleWidth - FORGIVENESS,
          top: groundY - obstacleHeight + FORGIVENESS,
          bottom: groundY - FORGIVENESS,
        };
        if (dinoBox.left < box.right && dinoBox.right > box.left && dinoBox.top < box.bottom && dinoBox.bottom > box.top) {
          game.phase = "over";
          setGameOver(true);
          setBestScore((score) => Math.max(score, Math.floor(game.distance / 10)));
          break;
        }
      }
    }

    function renderFrame(timestamp: number) {
      if (document.hidden) return;
      if (lastFrameTime && timestamp - lastFrameTime < frameInterval) {
        frameId = window.requestAnimationFrame(renderFrame);
        return;
      }
      const delta = lastFrameTime ? Math.min((timestamp - lastFrameTime) / 1000, 0.1) : 0;
      lastFrameTime = timestamp;
      update(delta);
      draw();
      frameId = window.requestAnimationFrame(renderFrame);
    }

    function resize() {
      const bounds = canvas!.getBoundingClientRect();
      const width = Math.min(720, bounds.width);
      const height = width / 3;
      const pixelRatio = window.devicePixelRatio || 1;
      game.width = width;
      game.height = height;
      canvas!.width = Math.round(width * pixelRatio);
      canvas!.height = Math.round(height * pixelRatio);
      context!.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
      context!.imageSmoothingEnabled = false;
      draw();
    }

    function jumpOrRestart() {
      if (game.phase === "over") {
        game.phase = "running";
        game.distance = 0;
        game.speed = 250;
        game.jumpOffset = 0;
        game.velocityY = 0;
        game.obstacles = [];
        setGameOver(false);
      } else if (game.phase === "idle") {
        game.phase = "running";
      } else if (game.jumpOffset !== 0 || game.velocityY !== 0) {
        return;
      }
      game.velocityY = JUMP_SPEED;
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.code !== "Space" && event.code !== "ArrowUp") return;
      const isFocused = document.activeElement === canvas;
      if (!isFocused && !canvas!.matches(":hover")) return;
      event.preventDefault();
      if (event.repeat) return;
      jumpOrRestart();
    }

    function handlePointerDown() {
      canvas!.focus({ preventScroll: true });
      jumpOrRestart();
    }

    function handleVisibilityChange() {
      if (document.hidden) {
        window.cancelAnimationFrame(frameId);
        frameId = 0;
        lastFrameTime = 0;
      } else if (!frameId) {
        frameId = window.requestAnimationFrame(renderFrame);
      }
    }

    const observer = new ResizeObserver(resize);
    observer.observe(canvas);
    resize();
    canvas.addEventListener("pointerdown", handlePointerDown);
    window.addEventListener("keydown", handleKeyDown);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    frameId = window.requestAnimationFrame(renderFrame);

    return () => {
      window.cancelAnimationFrame(frameId);
      observer.disconnect();
      canvas.removeEventListener("pointerdown", handlePointerDown);
      window.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, []);

  return (
    <div className="dino-game">
      <canvas
        ref={canvasRef}
        className="dino-game-canvas"
        tabIndex={0}
        aria-label="Dinosaur runner game. Press Space or Arrow Up, or tap, to jump."
      />
      <p className="dino-game-hint">
        <span>Press Space or tap to jump while your BOM is extracted</span>
        <span className="dino-best-score">BEST {String(bestScore).padStart(5, "0")}</span>
      </p>
      <span className="sr-only" aria-live="polite">
        {gameOver ? "Game over. Press Space or tap to restart." : ""}
      </span>
    </div>
  );
}
